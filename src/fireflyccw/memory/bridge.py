"""Qt WebChannel bridge for the two user-facing memory ledgers."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, Qt, Signal, Slot
from shiboken6 import isValid

from fireflyccw.conversation.store import ConversationStore

from .chat_network import ChatMemoryNetwork
from .code_ledger import CODE_MEMORY_KINDS, GuardrailLockedError, open_code_ledger
from .core import decode_row, utc_now
from .extraction_events import auto_memory_setting, set_auto_memory
from .extractors import backfill_chat_history, backfill_writing_project
from .writing_ledger import open_writing_ledger


class MemoryBridge(QObject):
    changed = Signal(str)
    statusMessage = Signal(str, str)

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False)

    @classmethod
    def _ok(cls, **payload):
        return cls._json({"ok": True, **payload})

    @classmethod
    def _error(cls, error):
        return cls._json({"ok": False, "error": str(error)})

    @staticmethod
    def _parse_object(payload_json, error_message="请求数据必须是 JSON 对象。"):
        payload = json.loads(payload_json or "{}")
        if not isinstance(payload, dict):
            raise ValueError(error_message)
        return payload

    def _chat(self):
        return ChatMemoryNetwork(self.owner.root)

    def _project(self):
        if getattr(self.owner, "mode", None) != "writing":
            return None
        project_id = getattr(self.owner, "active_project", None)
        if not project_id:
            return None
        self.owner.store.get_project(project_id)
        return project_id

    def _writing(self):
        project_id = self._project()
        if not project_id:
            return None, None
        return project_id, open_writing_ledger(self.owner.root, project_id)

    def _changed_kind(self, kind="context"):
        value = str(kind or "context")
        if value.startswith("writing"):
            return "writing"
        if value == "code" or value.startswith("code:"):
            return value
        return value

    @Slot(str)
    def notify_updated(self, kind="context"):
        self.changed.emit(self._changed_kind(kind))

    @Slot(str, str)
    def notify_status(self, kind, message):
        if message:
            self.statusMessage.emit(self._changed_kind(kind), str(message))

    def context_changed(self, kind="context"):
        self.changed.emit(self._changed_kind(kind))

    def _extraction_models(self, mode):
        fast_settings = None
        profiles = getattr(self.owner, "api_profiles", None)
        if profiles is not None and hasattr(profiles, "fast_translation_settings"):
            try:
                fast_settings = profiles.fast_translation_settings(mode)
            except Exception:
                fast_settings = None
        if fast_settings:
            try:
                fast = self.owner.model_factory(mode, settings=fast_settings, timeout=25, max_retries=0)
                if fast is not None and callable(getattr(fast, "invoke", None)):
                    try:
                        fallback = self.owner.model_factory(mode)
                    except Exception:
                        fallback = None
                    return fast, fallback
            except TypeError:
                pass
            except Exception:
                pass
        model = self.owner.model_factory(mode)
        if model is None or not callable(getattr(model, "invoke", None)):
            raise ValueError("模型不可用")
        return model, None

    @Slot(result=str)
    def writingBackfill(self):
        try:
            project_id = self._project()
            if not project_id:
                return self._error("请先新建或选择一个写作项目。")
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        return self._queue_backfill("writing", project_id)

    @Slot(result=str)
    def chatBackfill(self):
        return self._queue_backfill("chat")

    def _queue_backfill(self, mode, project_id=None):
        label = "写作" if mode == "writing" else "聊天"
        try:
            model, fallback = self._extraction_models(mode)
        except Exception:
            return self._error(f"请先在设置 → API 与模型中配置可用的{label}模型，再从历史提炼记忆。")
        root = self.owner.root

        def backfill():
            try:
                kwargs = {"model": model}
                if fallback is not None:
                    kwargs["fallback_model"] = fallback
                with closing(ConversationStore(root)) as store:
                    store.db.execute("PRAGMA query_only=ON")
                    if mode == "writing":
                        files_root = store.project_workspace_dir(project_id) or root / "writing" / project_id / "files"
                        summary = backfill_writing_project(root, project_id, store, files_root=files_root, **kwargs)
                    else:
                        summary = backfill_chat_history(root, store, **kwargs)
                        if (isinstance(summary, dict) and summary.get("ok", True)
                                and summary.get("turns_processed", 0) == 0):
                            with closing(ChatMemoryNetwork(root)) as network:
                                has_nodes = network.db.execute(
                                    "SELECT 1 FROM memory_nodes WHERE status IN ('active','dormant') LIMIT 1"
                                ).fetchone()
                                has_cursors = network.db.execute("SELECT 1 FROM memory_cursors LIMIT 1").fetchone()
                                if not has_nodes and has_cursors:
                                    with network.db:
                                        network.db.execute("DELETE FROM memory_cursors")
                                    summary = backfill_chat_history(root, store, **kwargs)
                done_message = ""
                extraction_failed = isinstance(summary, dict) and summary.get("ok") is False
                if isinstance(summary, dict):
                    if extraction_failed:
                        done_message = f"历史提炼失败：{summary.get('error', '提炼失败')}"
                    else:
                        turns = int(summary.get("turns_processed", 0))
                        if mode == "chat":
                            if turns == 0:
                                done_message = "历史提炼完成：没有新的未处理聊天对话。"
                            else:
                                done_message = (
                                    f"历史提炼完成：已处理 {turns} 轮对话，"
                                    f"新增 {int(summary.get('nodes', 0))} 个节点、"
                                    f"{int(summary.get('edges', 0))} 条连线。"
                                )
                        else:
                            added = sum(int(v) for v in (summary.get("extracted_counts") or {}).values())
                            done_message = (
                                "历史提炼完成：没有新的未处理写作对话。" if turns == 0
                                else f"历史提炼完成：已处理 {turns} 轮对话，登记 {added} 项写作记忆。"
                            )
                # Never emit a QWebChannel-bound signal from a non-Qt Python thread.
                if isValid(self):
                    if not extraction_failed:
                        QMetaObject.invokeMethod(
                            self, "notify_updated", Qt.ConnectionType.QueuedConnection, Q_ARG(str, mode),
                        )
                    if done_message:
                        QMetaObject.invokeMethod(
                            self, "notify_status", Qt.ConnectionType.QueuedConnection,
                            Q_ARG(str, mode), Q_ARG(str, done_message),
                        )
            except Exception as error:
                if isValid(self):
                    QMetaObject.invokeMethod(
                        self, "notify_status", Qt.ConnectionType.QueuedConnection,
                        Q_ARG(str, mode), Q_ARG(str, f"历史提炼失败：{error}"),
                    )
                raise

        try:
            self.owner.memory_queue.submit(backfill)
        except RuntimeError as error:
            return self._error(error)
        message = ("已开始在后台从当前项目历史提炼记忆…" if mode == "writing"
                   else "已开始在后台从历史对话提炼聊天记忆…")
        return self._ok(queued=True, message=message)

    @Slot(bool, result=str)
    def chatGraph(self, include_dormant=False):
        network = None
        try:
            network = self._chat()
            graph = network.export_graph(bool(include_dormant))
            graph["auto_memory_enabled"] = auto_memory_setting(network.db)[0]
            return self._ok(graph=graph)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, result=str)
    def chatNodeSources(self, node_id):
        network = None
        try:
            network = self._chat()
            node = network.get_node(int(node_id))
            versions = network.list_history(node["id"])
            history = [item for item in versions if item["review_state"] == "accepted"]
            sources = network.list_sources(node["id"])
            # A corrected draft is not a former accepted fact. Keep its evidence
            # visible without attributing the user's revised wording to the model.
            if node["memory_origin"] == "manual" and any(
                item["id"] == node["supersedes_id"] and item["review_state"] == "candidate" for item in versions
            ):
                sources.extend({**source, "before_edit": True}
                               for source in network.list_sources(node["supersedes_id"]))
            return self._ok(sources=sources, history=history)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(bool, result=str)
    def chatSetAutoMemory(self, enabled):
        try:
            with self._chat() as network:
                set_auto_memory(network.db, bool(enabled))
            self.changed.emit("chat")
            return self._ok(auto_memory_enabled=bool(enabled))
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)

    @Slot(int, result=str)
    def chatRestoreNode(self, node_id):
        try:
            with self._chat() as network:
                node = network.restore_node(int(node_id))
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)

    @Slot(str, result=str)
    def chatSaveNode(self, payload_json):
        network = None
        try:
            payload = self._parse_object(payload_json)
            fields = {
                key: payload[key] for key in (
                    "node_type", "label", "summary", "aliases", "pinned", "strength",
                    "activation", "epistemic_type", "decay_rate", "valid_from", "valid_to",
                    "fact_key", "confidence", "sensitivity", "review_state",
                ) if key in payload
            }
            if "id" in payload and payload["id"] not in (None, ""):
                network = self._chat()
                node = network.edit_node(int(payload["id"]), **fields)
            else:
                network = self._chat()
                for key in ("node_type", "label"):
                    if key not in fields:
                        raise ValueError(f"缺少字段：{key}")
                node = network.upsert_node(source="manual", **fields)
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, TypeError, json.JSONDecodeError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, result=str)
    def chatAcceptNode(self, node_id):
        network = None
        try:
            network = self._chat()
            node = network.accept_node(int(node_id))
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, result=str)
    def chatRejectNode(self, node_id):
        network = None
        try:
            network = self._chat()
            node = network.reject_node(int(node_id))
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, bool, result=str)
    def chatTogglePin(self, node_id, pinned=True):
        network = None
        try:
            network = self._chat()
            node = network.pin_node(int(node_id), bool(pinned))
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, result=str)
    def chatWakeNode(self, node_id):
        network = None
        try:
            network = self._chat()
            node = network.wake_node(int(node_id))
            self.changed.emit("chat")
            return self._ok(node=node)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, bool, result=str)
    def chatDeleteNode(self, node_id, suppress=True):
        network = None
        try:
            network = self._chat()
            network.delete_node(int(node_id), bool(suppress))
            self.changed.emit("chat")
            return self._ok(node_id=int(node_id), suppress=bool(suppress))
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, int, str, float, result=str)
    def chatSaveEdge(self, source_id, target_id, relation, weight=0.6):
        network = None
        try:
            network = self._chat()
            edge = network.upsert_edge(int(source_id), int(target_id), str(relation), weight=float(weight))
            self.changed.emit("chat")
            return self._ok(edge=edge)
        except (OSError, ValueError, TypeError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(int, result=str)
    def chatDeleteEdge(self, edge_id):
        network = None
        try:
            network = self._chat()
            network.delete_edge(int(edge_id))
            self.changed.emit("chat")
            return self._ok(edge_id=int(edge_id))
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(result=str)
    def chatRunDecay(self):
        network = None
        try:
            network = self._chat()
            result = network.apply_decay()
            graph = network.export_graph(include_dormant=True)
            self.changed.emit("chat")
            return self._ok(result=result, graph=graph)
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @Slot(str, result=str)
    def chatPreviewRecall(self, query):
        network = None
        try:
            network = self._chat()
            preview = network.recall(str(query or ""), reinforce=False)
            return self._ok(preview=preview, **preview)
        except (OSError, ValueError, TypeError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if network:
                network.close()

    @staticmethod
    def _empty_code_snapshot():
        return {
            "ok": False,
            "entries": [],
            "repo_docs": [],
            "counts": {kind: 0 for kind in CODE_MEMORY_KINDS},
        }

    def _code_snapshot_data(self):
        if getattr(self.owner, "mode", None) != "code":
            return self._empty_code_snapshot()
        project_id = getattr(self.owner, "active_project", None)
        if not project_id:
            return self._empty_code_snapshot()
        project = self.owner.store.get_project(project_id)
        workspace_root = (
            self.owner.store.project_workspace_dir(project_id)
            or Path(self.owner.root) / "code" / project_id / "files"
        )
        with closing(open_code_ledger(self.owner.root, project_id)) as ledger:
            entries = ledger.list_entries()
            docs = ledger.detect_repo_instructions(workspace_root)
        counts = {kind: sum(item["kind"] == kind for item in entries)
                  for kind in CODE_MEMORY_KINDS}
        return {
            "ok": True,
            "project_id": project_id,
            "project_name": project.get("name", project_id),
            "repo_docs": [item["name"] for item in docs],
            "entries": entries,
            "counts": counts,
        }

    @Slot(result=str)
    def codeSnapshot(self):
        try:
            return self._json(self._code_snapshot_data())
        except (OSError, ValueError, sqlite3.Error) as error:
            payload = self._empty_code_snapshot()
            payload["error"] = str(error)
            return self._json(payload)

    def _code_mutation(self, callback, message):
        ledger = None
        try:
            if getattr(self.owner, "mode", None) != "code" or not getattr(
                self.owner, "active_project", None
            ):
                raise ValueError("请先新建或选择一个代码项目。")
            project_id = self.owner.active_project
            ledger = open_code_ledger(self.owner.root, project_id)
            result = callback(ledger)
            ledger.close()
            ledger = None
            snapshot = self._code_snapshot_data()
            self.changed.emit(f"code:{project_id}")
            return self._ok(message=message, result=result, snapshot=snapshot)
        except (OSError, ValueError, TypeError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if ledger:
                ledger.close()

    @Slot(str, str, str, bool, str, result=str)
    def upsertCodeMemory(self, kind, title, content, locked=False, entry_id=""):
        return self._code_mutation(
            lambda ledger: ledger.upsert_entry(
                str(kind), str(title), str(content), locked=bool(locked),
                actor="user", entry_id=str(entry_id or ""),
            ),
            "工程记忆已保存。",
        )

    @Slot(str, result=str)
    def deleteCodeMemory(self, entry_id):
        return self._code_mutation(
            lambda ledger: {"deleted": ledger.delete_entry(str(entry_id), actor="user")},
            "工程记忆已删除。",
        )

    @Slot(str, bool, result=str)
    def setCodeMemoryLocked(self, entry_id, locked):
        return self._code_mutation(
            lambda ledger: ledger.set_locked(str(entry_id), bool(locked), actor="user"),
            "工程记忆锁定状态已更新。",
        )

    @Slot(result=str)
    def writingState(self):
        ledger = None
        try:
            project_id = self._project()
            if not project_id:
                return self._ok(project_id="", project_name="", state=None, history=[])
            project = self.owner.store.get_project(project_id)
            ledger = open_writing_ledger(self.owner.root, project_id)
            return self._ok(
                project_id=project_id,
                project_name=project.get("name", project_id),
                state=ledger.export_state(),
                history=ledger.charter_history(),
            )
        except (OSError, ValueError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if ledger:
                ledger.close()

    def _writing_result(self, callback):
        ledger = None
        try:
            project_id, ledger = self._writing()
            if not project_id:
                return self._ok(project_id="", state=None, history=[])
            result = callback(ledger)
            self.changed.emit("writing")
            return self._ok(
                project_id=project_id, result=result, state=ledger.export_state(),
                history=ledger.charter_history(),
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError, sqlite3.Error) as error:
            return self._error(error)
        finally:
            if ledger:
                ledger.close()

    @Slot(str, result=str)
    def writingUpdateCharter(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            reason = payload.pop("reason", "")
            return ledger.update_charter(actor="user", reason=reason, **payload)
        return self._writing_result(save)

    @Slot(str, result=str)
    def writingUpsertSection(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            key = payload.pop("section_key", "")
            return ledger.upsert_section(key, **payload)
        return self._writing_result(save)

    @Slot(str, result=str)
    def writingAddGap(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            return ledger.add_open_gap(
                payload.get("section_key", ""), payload.get("gap_type", "data"),
                payload.get("description", ""), source_ref=payload.get("source_ref", ""),
            )
        return self._writing_result(save)

    @Slot(int, result=str)
    def writingResolveGap(self, gap_id):
        return self._writing_result(lambda ledger: ledger.resolve_open_gap(int(gap_id)))

    @Slot(str, result=str)
    def writingUpsertTerm(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            canonical = payload.pop("canonical_term", "")
            return ledger.upsert_term(canonical, actor="user", **payload)
        return self._writing_result(save)

    @Slot(str, result=str)
    def writingAddClaim(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            return ledger.add_claim(payload.pop("claim_text", ""), **payload)
        return self._writing_result(save)

    @Slot(str, result=str)
    def writingUpsertFact(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            key = payload.pop("fact_key", "")
            value = payload.pop("value_text", "")
            return ledger.upsert_locked_fact(key, value, **payload)
        return self._writing_result(save)

    @Slot(str, result=str)
    def writingAddDecision(self, payload_json):
        def save(ledger):
            payload = self._parse_object(payload_json)
            return ledger.record_revision_decision(payload.pop("summary", ""), **payload)
        return self._writing_result(save)

    @Slot(int, str, result=str)
    def writingResolveAlert(self, alert_id, status):
        def resolve(ledger):
            if status not in {"acknowledged", "resolved"}:
                raise ValueError("告警状态必须为 acknowledged 或 resolved。")
            with ledger.db:
                cursor = ledger.db.execute(
                    "UPDATE consistency_alerts SET status=?,resolved_at=? WHERE id=?",
                    (status, utc_now() if status == "resolved" else None, int(alert_id)),
                )
                if not cursor.rowcount:
                    raise ValueError("告警不存在。")
            row = ledger.db.execute(
                "SELECT * FROM consistency_alerts WHERE id=?", (int(alert_id),)
            ).fetchone()
            return decode_row(row)
        return self._writing_result(resolve)

    @Slot(str, str, result=str)
    def writingAuditText(self, text, section_key=""):
        def audit(ledger):
            return ledger.audit_text(str(text or ""), section_key=str(section_key or ""))
        return self._writing_result(audit)
