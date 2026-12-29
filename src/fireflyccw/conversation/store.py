"""UI conversation records, separate from Agent checkpoints and long-term memory."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import sqlite3
from pathlib import Path
from uuid import uuid4

from fireflyccw.thinking import TOOL_REPLY_FALLBACK, bounded_thinking, is_tool_markup
from fireflyccw.storage_cache import FIGURE_REF_RE, clean_figures, read_cache_policy


MAX_ATTACHMENT_SIZE = 50 * 1024 * 1024
MODES = ("chat", "code")
PROJECT_MODES = frozenset({"code"})
DESKTOP_COMPANION_KIND = "desktop_companion"
DESKTOP_COMPANION_TITLE = "桌面互动"


class ConversationStore:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.attachments_root = root / "attachments"
        self.db = sqlite3.connect(root / "conversations.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                workspace_path TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, mode TEXT NOT NULL, title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT '',
                custom_title INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL,
                role TEXT NOT NULL, content TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_conversation_id
                ON messages(conversation_id, id);
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                name TEXT NOT NULL, stored_name TEXT NOT NULL,
                size INTEGER NOT NULL, mime TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now'))
            );
            CREATE INDEX IF NOT EXISTS attachments_conversation_id
                ON attachments(conversation_id);
        """)
        # Existing local attachments become drafts; existing messages remain sent.
        with self.db:
            for table, name, definition in [
                ("projects", "mode", "TEXT NOT NULL DEFAULT 'writing'"),
                ("conversations", "workflow_json", "TEXT NOT NULL DEFAULT ''"),
                ("attachments", "message_id", "INTEGER"),
                ("messages", "status", "TEXT NOT NULL DEFAULT 'sent'"),
                ("messages", "thinking_json", "TEXT NOT NULL DEFAULT ''"),
                ("messages", "review_json", "TEXT NOT NULL DEFAULT ''"),
                ("messages", "code_refs_json", "TEXT NOT NULL DEFAULT ''"),
                ("messages", "code_workflow_json", "TEXT NOT NULL DEFAULT ''"),
                ("messages", "queued_after", "INTEGER"),
                ("messages", "created_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                columns = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                if name not in columns:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(conversations)")}
            if "archived" not in columns:
                self.db.execute("ALTER TABLE conversations ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            if "workspace_path" not in columns:
                self.db.execute("ALTER TABLE conversations ADD COLUMN workspace_path TEXT NOT NULL DEFAULT ''")
            if "project_id" not in columns:
                self.db.execute("ALTER TABLE conversations ADD COLUMN project_id TEXT NOT NULL DEFAULT ''")
            if "kind" not in columns:
                self.db.execute("ALTER TABLE conversations ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
            if "custom_title" not in columns:
                self.db.execute("ALTER TABLE conversations ADD COLUMN custom_title INTEGER NOT NULL DEFAULT 0")
            self.db.execute("CREATE INDEX IF NOT EXISTS conversations_project_id ON conversations(project_id)")
            self.db.execute("CREATE INDEX IF NOT EXISTS projects_mode ON projects(mode)")
            self.db.execute("""
                INSERT OR IGNORE INTO projects(id,name,workspace_path,archived,updated_at)
                SELECT id,title,workspace_path,archived,updated_at FROM conversations
                WHERE mode='writing' AND (project_id IS NULL OR project_id='')
            """)
            self.db.execute("""
                UPDATE conversations SET project_id=id
                WHERE mode='writing' AND (project_id IS NULL OR project_id='')
            """)

    def recover_interrupted(self):
        """Called once by the desktop bridge at startup, not by read-only stores."""
        with self.db:
            self.db.execute("UPDATE messages SET status='failed' WHERE role='user' AND status='sending' AND conversation_id IN (SELECT id FROM conversations WHERE mode IN ('chat','code'))")

    @staticmethod
    def validate_workspace_dir(path: str | Path) -> Path:
        raw = str(path or "").strip()
        if not raw:
            raise ValueError("请选择有效的本地项目文件夹。")
        resolved = Path(raw).expanduser().resolve()
        if resolved == resolved.parent:
            raise ValueError("不能直接将磁盘根目录作为代码项目文件夹，请创建或选择子文件夹。")
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError("所选项目文件夹不存在或不是有效目录。")
        return resolved

    def create_project(self, *, name=None, workspace_path=None, mode="code") -> dict:
        if mode not in PROJECT_MODES:
            raise ValueError("未知模式")
        workspace = ""
        if workspace_path is not None:
            resolved = self.validate_workspace_dir(workspace_path)
            existing = self.find_project_by_workspace(resolved, mode=mode)
            if existing:
                return existing
            workspace = str(resolved)
            name = name or resolved.name
        key = uuid4().hex
        with self.db:
            self.db.execute("INSERT INTO projects(id,name,workspace_path,mode) VALUES (?,?,?,?)",
                            (key, (name or "").strip() or (
                                "新代码项目" if mode == "code" else "新项目"), workspace, mode))
        return self.get_project(key)

    def get_project(self, project_id: str) -> dict:
        row = self.db.execute("SELECT * FROM projects WHERE mode='code' AND id=?", (project_id,)).fetchone()
        if row is None:
            raise ValueError("项目不存在")
        return dict(row)

    def list_projects(self, *, archived=False, mode="code") -> list[dict]:
        if mode is not None and mode not in PROJECT_MODES:
            raise ValueError("未知模式")
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM projects WHERE mode='code' AND archived=? ORDER BY updated_at DESC, rowid DESC",
            (int(archived),),
        )]

    def find_project_by_workspace(self, workspace_path, *, mode="code") -> dict | None:
        resolved = os.path.normcase(str(Path(workspace_path).expanduser().resolve()))
        for item in self.list_projects(mode=mode):
            if item["workspace_path"]:
                try:
                    if os.path.normcase(str(Path(item["workspace_path"]).expanduser().resolve())) == resolved:
                        return item
                except OSError:
                    continue
        return None

    def set_project_workspace(self, project_id, workspace_path, *, rename=True) -> dict:
        item = self.get_project(project_id)
        resolved = self.validate_workspace_dir(workspace_path)
        existing = self.find_project_by_workspace(resolved, mode=item["mode"])
        if existing and existing["id"] != project_id:
            raise ValueError("该文件夹已绑定其他项目，请打开已有项目。")
        name = item["name"]
        if rename and (name in {"新项目", "新代码项目", "新的写作", ""} or
                       (item["workspace_path"] and Path(item["workspace_path"]).name == name)):
            name = resolved.name
        with self.db:
            self.db.execute(
                "UPDATE projects SET workspace_path=?,name=?,updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?",
                (str(resolved), name, project_id),
            )
            self.db.execute("UPDATE conversations SET workspace_path=? WHERE project_id=?",
                            (str(resolved), project_id))
        return self.get_project(project_id)

    def project_workspace_dir(self, project_id) -> Path | None:
        raw = self.get_project(project_id)["workspace_path"]
        return Path(raw).expanduser().resolve() if raw else None

    def list_project_conversations(self, project_id, *, archived=False) -> list[dict]:
        self.get_project(project_id)
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM conversations WHERE project_id=? AND archived=? ORDER BY updated_at DESC,rowid DESC",
            (project_id, int(archived)),
        )]

    def delete_project(self, project_id) -> None:
        project = self.get_project(project_id)
        keys = [row["id"] for row in self.db.execute(
            "SELECT id FROM conversations WHERE project_id=?", (project_id,))]
        with self.db:
            for key in keys:
                self.db.execute("DELETE FROM messages WHERE conversation_id=?", (key,))
                self.db.execute("DELETE FROM attachments WHERE conversation_id=?", (key,))
            self.db.execute("DELETE FROM conversations WHERE project_id=?", (project_id,))
            self.db.execute("DELETE FROM projects WHERE id=?", (project_id,))
        if read_cache_policy(self.root)[0]:
            try:
                clean_figures(self.root, unreferenced_only=True)
            except Exception:
                pass
        try:
            self._remove_conversation_dir(project.get("mode") or "writing", project_id)
            for key in keys:
                self._remove_attachment_dir(key)
        except (OSError, ValueError) as error:
            raise ValueError("项目记录已删除，但内部文件清理失败，请手动检查数据目录。") from error

    def create(self, mode: str, *, title: str | None = None,
               workspace_path: str | Path | None = None, project_id: str | None = None,
               kind: str = "") -> str:
        if mode not in MODES:
            raise ValueError("未知模式")
        kind = str(kind or "") if mode == "chat" else ""
        workspace = ""
        if mode in PROJECT_MODES:
            project = self.get_project(project_id) if project_id else self.create_project(
                workspace_path=workspace_path, mode=mode)
            if project["mode"] != mode:
                raise ValueError("项目模式与会话模式不一致。")
            project_id, workspace = project["id"], project["workspace_path"]
        else:
            if workspace_path is not None:
                raise ValueError("仅编程模式支持绑定本地项目文件夹。")
            project_id = ""
        key = uuid4().hex
        label = " ".join(str(title or "").split()).strip()[:36] or (
            "新对话" if mode == "chat" else "新会话"
        )
        with self.db:
            self.db.execute(
                "INSERT INTO conversations(id, mode, title, workspace_path, project_id, kind) VALUES (?, ?, ?, ?, ?, ?)",
                (key, mode, label, workspace, project_id, kind),
            )
            if project_id:
                self.db.execute("UPDATE projects SET archived=0,updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?",
                                (project_id,))
        return key

    def set_workspace(self, key: str, workspace_path: str | Path, *, rename: bool = True) -> dict:
        item = self.get(key)
        if item["mode"] not in PROJECT_MODES:
            raise ValueError("仅编程模式支持绑定本地项目文件夹。")
        self.set_project_workspace(item["project_id"], workspace_path, rename=rename)
        return self.get(key)

    def find_by_workspace(self, workspace_path: str | Path, *, mode="code") -> dict | None:
        project = self.find_project_by_workspace(workspace_path, mode=mode)
        items = self.list_project_conversations(project["id"]) if project else []
        return items[0] if items else None

    def workspace_dir(self, key: str) -> Path | None:
        item = self.get(key)
        if item["mode"] in PROJECT_MODES and item["project_id"]:
            return self.project_workspace_dir(item["project_id"])
        raw = (item.get("workspace_path") or "").strip()
        if not raw:
            return None
        return Path(raw).expanduser().resolve()

    def get(self, key: str) -> dict:
        row = self.db.execute("SELECT * FROM conversations WHERE mode IN ('chat','code') AND id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("会话不存在")
        return dict(row)

    def save_workflow(self, key: str, values: dict) -> None:
        with self.db:
            self.db.execute(
                "UPDATE conversations SET workflow_json=? WHERE id=? AND mode='code'",
                (json.dumps(values), key),
            )

    def rename(self, key: str, title: str) -> dict:
        self.get(key)
        cleaned = " ".join(str(title or "").split()).strip()[:36]
        if not cleaned:
            raise ValueError("会话标题不能为空。")
        with self.db:
            self.db.execute(
                "UPDATE conversations SET title=?, custom_title=1 WHERE id=?",
                (cleaned, key),
            )
        return self.get(key)

    def find_desktop_companion(self, *, archived: bool = False) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM conversations "
            "WHERE archived=? AND mode='chat' AND kind=? "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
            (int(archived), DESKTOP_COMPANION_KIND),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_or_create_desktop_companion(self) -> str:
        item = self.find_desktop_companion()
        return item["id"] if item else self.create(
            "chat", title=DESKTOP_COMPANION_TITLE, kind=DESKTOP_COMPANION_KIND
        )

    def list(self, mode: str | None = None, archived: bool = False) -> list[dict]:
        clauses = ["archived=?", "mode IN ('chat','code')"]
        params: list[object] = [int(archived)]
        if mode is not None:
            if mode not in MODES:
                raise ValueError("未知模式")
            clauses.append("mode=?")
            params.append(mode)
        query = (
            "SELECT * FROM conversations WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC, rowid DESC"
        )
        return [dict(row) for row in self.db.execute(query, params)]

    def _conversation_dir(self, mode: str, key: str) -> Path:
        if mode not in MODES:
            raise ValueError("未知模式")
        parent = (self.root / mode).resolve()
        if (parent / key).is_symlink() or (parent / key).is_junction():
            raise ValueError("会话目录不能是符号链接或目录联接")
        target = (parent / key).resolve()
        if target == parent or parent not in target.parents:
            raise ValueError("会话目录路径无效")
        return target

    def _remove_conversation_dir(self, mode: str, key: str) -> None:
        target = self._conversation_dir(mode, key)
        if not target.exists():
            return
        if not target.is_dir():
            raise ValueError("会话目录不是文件夹")
        shutil.rmtree(target)

    def _remove_attachment_dir(self, key: str) -> None:
        parent = self.attachments_root.resolve()
        if (parent / key).is_symlink() or (parent / key).is_junction():
            raise ValueError("附件目录不能是符号链接或目录联接")
        target = (parent / key).resolve()
        if target == parent or parent not in target.parents:
            raise ValueError("附件目录路径无效")
        if not target.exists():
            return
        if not target.is_dir():
            raise ValueError("附件目录不是文件夹")
        shutil.rmtree(target)

    def archive(self, key: str) -> None:
        self.get(key)
        with self.db:
            self.db.execute("UPDATE conversations SET archived=1 WHERE id=?", (key,))

    def restore(self, key: str) -> None:
        item = self.get(key)
        with self.db:
            self.db.execute("UPDATE conversations SET archived=0 WHERE id=?", (key,))
            if item["project_id"]:
                self.db.execute("UPDATE projects SET archived=0 WHERE id=?", (item["project_id"],))

    def delete(self, key: str, *, clean_orphans: bool = True) -> None:
        item = self.get(key)
        with self.db:
            self.db.execute("DELETE FROM messages WHERE conversation_id=?", (key,))
            self.db.execute("DELETE FROM attachments WHERE conversation_id=?", (key,))
            self.db.execute("DELETE FROM conversations WHERE id=?", (key,))
        if clean_orphans and read_cache_policy(self.root)[0]:
            try:
                clean_figures(self.root, unreferenced_only=True)
            except Exception:
                pass
        try:
            if item["mode"] not in PROJECT_MODES:
                self._remove_conversation_dir(item["mode"], key)
            self._remove_attachment_dir(key)
        except (OSError, ValueError) as error:
            raise ValueError("会话记录已删除，但文件清理失败，请手动检查数据目录。") from error

    def messages(self, key: str) -> list[dict]:
        messages = []
        for row in self.db.execute(
            "SELECT id,role,content,status,thinking_json,review_json,code_refs_json,code_workflow_json,created_at FROM messages "
            "WHERE conversation_id=? ORDER BY COALESCE(queued_after,id), queued_after IS NOT NULL, id", (key,)
        ):
            message = dict(row)
            if message["role"] == "assistant" and is_tool_markup(message["content"]):
                message["content"] = TOOL_REPLY_FALLBACK
            raw = message.pop("thinking_json")
            try:
                message["thinking"] = bounded_thinking(json.loads(raw)) if raw else None
            except (ValueError, TypeError, OverflowError):
                message["thinking"] = None
            raw = message.pop("review_json")
            try:
                review = json.loads(raw) if raw else None
                message["review"] = review if isinstance(review, dict) else None
            except (ValueError, TypeError, OverflowError):
                message["review"] = None
            raw = message.pop("code_refs_json")
            if raw:
                try:
                    refs = json.loads(raw)
                    if isinstance(refs, list) and all(isinstance(ref, dict) for ref in refs):
                        message["code_context_refs"] = refs
                except (ValueError, TypeError):
                    pass
            raw = message.pop("code_workflow_json")
            if raw:
                try:
                    workflow = json.loads(raw)
                    if isinstance(workflow, dict):
                        message["code_workflow"] = workflow
                except (ValueError, TypeError):
                    pass
            messages.append(message)
        return messages

    def attachments(self, key: str) -> list[dict]:
        self.get(key)
        return [dict(row) for row in self.db.execute(
            "SELECT id,conversation_id,name,stored_name,size,mime,created_at,message_id FROM attachments "
            "WHERE conversation_id=? ORDER BY created_at,id", (key,)
        )]

    def image_references(self, key: str, message_id: int, current: list[dict]) -> dict[str, list[Path]]:
        """Snapshot the selectable image groups before handing a turn to the worker."""
        folder = self.attachments_root / key

        def upload(name):
            if not name or Path(name).name != name or ":" in name:
                raise ValueError("图片附件路径无效。")
            return folder / name

        latest = self.db.execute(
            "SELECT stored_name FROM attachments WHERE conversation_id=? AND mime LIKE 'image/%' "
            "AND message_id=(SELECT MAX(m.id) FROM messages m JOIN attachments a ON a.message_id=m.id "
            "WHERE m.conversation_id=? AND m.role='user' AND m.status='sent' AND m.id<? "
            "AND a.mime LIKE 'image/%') ORDER BY created_at,id", (key, key, message_id),
        )
        row = self.db.execute(
            "SELECT content FROM messages WHERE conversation_id=? AND role='assistant' AND id<? "
            "AND content LIKE '%firefly-figure://%' ORDER BY id DESC LIMIT 1", (key, message_id),
        ).fetchone()
        figures = FIGURE_REF_RE.findall(row[0]) if row else []
        return {
            "auto": [upload(a["stored_name"]) for a in current
                     if a["conversation_id"] == key and a["mime"].startswith("image/")],
            "last_upload": [upload(a[0]) for a in latest],
            "previous": [self.root / "figures" / name for name in figures],
        }

    @staticmethod
    def _display_name(source: Path) -> str:
        name = source.name.replace("\x00", "").strip()
        return name[:240] or "未命名文件"

    @staticmethod
    def _stored_name(attachment_id: str, name: str) -> str:
        safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._ -]", "_", name).strip(" .")
        return f"{attachment_id}_{safe[:180] or 'file'}"

    @staticmethod
    def _is_link(path: Path) -> bool:
        checker = getattr(path, "is_junction", None)
        return path.is_symlink() or bool(checker and checker())

    def _prepare_attachment_dir(self, key: str, stored_name: str) -> tuple[Path, Path]:
        parent = self.attachments_root.resolve()
        if self._is_link(self.attachments_root):
            raise ValueError("附件目录不能是符号链接或目录联接")
        raw_dir = parent / key
        if self._is_link(raw_dir):
            raise ValueError("附件目录不能是符号链接或目录联接")
        target_dir = raw_dir.resolve()
        if target_dir == parent or parent not in target_dir.parents:
            raise ValueError("附件目录路径无效")
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / stored_name
        if self._is_link(target) or target.parent != target_dir:
            raise ValueError("附件文件路径无效")
        return target_dir, target

    def add_attachment(self, key: str, source_path: str | Path) -> dict:
        self.get(key)
        source = Path(source_path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError("只能上传文件，不能上传文件夹。")
        size = source.stat().st_size
        if size > MAX_ATTACHMENT_SIZE:
            raise ValueError("单个文件不能超过 50 MB。")
        attachment_id = uuid4().hex
        name = self._display_name(source)
        stored_name = self._stored_name(attachment_id, name)
        _, target = self._prepare_attachment_dir(key, stored_name)
        try:
            shutil.copy2(source, target)
            with self.db:
                self.db.execute(
                    "INSERT INTO attachments(id,conversation_id,name,stored_name,size,mime) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        attachment_id, key, name, stored_name, size,
                        mimetypes.guess_type(name)[0] or "application/octet-stream",
                    ),
                )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return dict(self.db.execute(
            "SELECT id,conversation_id,name,stored_name,size,mime,created_at,message_id FROM attachments WHERE id=?",
            (attachment_id,),
        ).fetchone())

    def add_attachment_bytes(
        self, key: str, name: str, data: bytes, mime: str | None = None
    ) -> dict:
        self.get(key)
        name = str(name or "未命名文件")
        if not data:
            raise ValueError("粘贴的文件内容为空。")
        if len(data) > MAX_ATTACHMENT_SIZE:
            raise ValueError("单个文件不能超过 50 MB。")
        mime = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        image_suffixes = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "image/gif": ".gif",
        }
        if not Path(name).suffix and mime in image_suffixes:
            name = f"{name}{image_suffixes[mime]}"
        name = self._display_name(Path(name))
        attachment_id = uuid4().hex
        stored_name = self._stored_name(attachment_id, name)
        _, target = self._prepare_attachment_dir(key, stored_name)
        try:
            target.write_bytes(data)
            with self.db:
                self.db.execute(
                    "INSERT INTO attachments(id,conversation_id,name,stored_name,size,mime) "
                    "VALUES (?,?,?,?,?,?)",
                    (attachment_id, key, name, stored_name, len(data), mime),
                )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return dict(self.db.execute(
            "SELECT id,conversation_id,name,stored_name,size,mime,created_at,message_id "
            "FROM attachments WHERE id=?",
            (attachment_id,),
        ).fetchone())

    def remove_attachment(self, key: str, attachment_id: str) -> None:
        self.get(key)
        row = self.db.execute(
            "SELECT stored_name FROM attachments WHERE id=? AND conversation_id=? AND message_id IS NULL",
            (attachment_id, key),
        ).fetchone()
        if row is None:
            raise ValueError("附件不存在。")
        target = (self.attachments_root / key / row["stored_name"]).resolve()
        folder = (self.attachments_root / key).resolve()
        if folder not in target.parents:
            raise ValueError("附件路径无效。")
        try:
            target.unlink(missing_ok=True)
        except OSError as error:
            raise ValueError("附件文件删除失败，请检查文件是否被其他程序占用。") from error
        with self.db:
            self.db.execute(
                "DELETE FROM attachments WHERE id=? AND conversation_id=?",
                (attachment_id, key),
            )

    def delete_message(self, key: str, message_id: int) -> bool:
        stored_names = [
            row["stored_name"] for row in self.db.execute(
                "SELECT stored_name FROM attachments WHERE conversation_id=? AND message_id=?",
                (key, message_id),
            ).fetchall()
        ]
        with self.db:
            self.db.execute(
                "DELETE FROM attachments WHERE conversation_id=? AND message_id=?",
                (key, message_id),
            )
            cur = self.db.execute(
                "DELETE FROM messages WHERE conversation_id=? AND id=?", (key, message_id),
            )
        if stored_names:
            folder = self.attachments_root / key
            try:
                if folder.is_dir() and not folder.is_symlink():
                    resolved_folder = folder.resolve()
                    for name in stored_names:
                        if not name or any(c in name for c in ("/", "\\", ":", "\0")) or ".." in name:
                            continue
                        target = (folder / name).resolve()
                        if target.parent == resolved_folder and target.is_file():
                            target.unlink(missing_ok=True)
            except OSError:
                pass
        return cur.rowcount > 0

    def append(self, key: str, role: str, content: str, thinking: dict | None = None,
               review: dict | None = None, *, superseded_error_id: int | None = None,
               queued_ids=()) -> int:
        item = self.get(key)
        thinking = bounded_thinking(thinking)
        raw = json.dumps(thinking, ensure_ascii=False) if thinking else ""
        review_raw = json.dumps(review, ensure_ascii=False) if review is not None else ""
        with self.db:
            if (role == "user" and item.get("kind") != DESKTOP_COMPANION_KIND
                    and not item.get("custom_title") and not self.db.execute(
                "SELECT 1 FROM messages WHERE conversation_id=?"
                + (" AND role='user'" if item["mode"] in PROJECT_MODES else "") + " LIMIT 1", (key,)
            ).fetchone()):
                self.db.execute("UPDATE conversations SET title=? WHERE id=?", (" ".join(content.split())[:24], key))
            cursor = self.db.execute(
                "INSERT INTO messages(conversation_id,role,content,thinking_json,review_json,created_at) "
                "VALUES (?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                (key, role, content, raw, review_raw),
            )
            # Queue entries already have stable IDs for their attachments and retries.
            # Show them after the reply that released them, even after reopening the app.
            if queued_ids:
                self.db.executemany(
                    "UPDATE messages SET queued_after=? WHERE conversation_id=? AND id=? AND role='user'",
                    [(cursor.lastrowid, key, message_id) for message_id in queued_ids],
                )
            self.db.execute("UPDATE conversations SET updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?", (key,))
            if item["project_id"]:
                self.db.execute("UPDATE projects SET updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?",
                                (item["project_id"],))
            # Insert first so SQLite cannot reuse the old error's id. Commit both together.
            if superseded_error_id is not None:
                self.db.execute("DELETE FROM messages WHERE conversation_id=? AND id=?", (key, superseded_error_id))
        return cursor.lastrowid

    def update_thinking(self, key: str, message_id: int, thinking: dict) -> bool:
        thinking = bounded_thinking(thinking)
        if thinking is None:
            return False
        with self.db:
            cursor = self.db.execute(
                "UPDATE messages SET thinking_json=? WHERE conversation_id=? AND id=? AND role='assistant'",
                (json.dumps(thinking, ensure_ascii=False), key, message_id),
            )
        return cursor.rowcount > 0

    def submit(self, key: str, text: str, *, code_refs: list[dict] | None = None,
               code_workflow: dict | None = None, attach_drafts: bool = True) -> int:
        """Store a user turn with its workflow and any attachments submitted with it."""
        item = self.get(key)
        with self.db:
            first = not self.db.execute(
                "SELECT 1 FROM messages WHERE conversation_id=?"
                + (" AND role='user'" if item["mode"] in PROJECT_MODES else "") + " LIMIT 1", (key,)
            ).fetchone()
            cursor = self.db.execute(
                "INSERT INTO messages(conversation_id,role,content,status,created_at,code_refs_json,code_workflow_json) "
                "VALUES (?,'user',?,'sending',strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?)",
                (key, text, json.dumps(code_refs, ensure_ascii=False) if code_refs else "",
                 json.dumps(code_workflow) if code_workflow else ""),
            )
            message_id = cursor.lastrowid
            if attach_drafts:
                self.db.execute(
                    "UPDATE attachments SET message_id=? WHERE conversation_id=? AND message_id IS NULL",
                    (message_id, key),
                )
            if first and item.get("kind") != DESKTOP_COMPANION_KIND and not item.get("custom_title"):
                title = text or next((a["name"] for a in self.attachments(key)), "附件")
                self.db.execute("UPDATE conversations SET title=? WHERE id=?", (" ".join(title.split())[:24], key))
            self.db.execute("UPDATE conversations SET updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?", (key,))
            if item["project_id"]:
                self.db.execute("UPDATE projects SET updated_at=strftime('%Y-%m-%dT%H:%M:%f','now') WHERE id=?",
                                (item["project_id"],))
        return message_id

    def update_code_refs(self, key: str, message_id: int, refs: list[dict]):
        with self.db:
            self.db.execute(
                "UPDATE messages SET code_refs_json=? WHERE conversation_id=? AND id=? AND role='user'",
                (json.dumps(refs, ensure_ascii=False), key, message_id),
            )

    def set_message_status(self, key: str, message_id: int, status: str):
        if status not in {"sending", "sent", "failed"}:
            raise ValueError("无效的消息状态。")
        with self.db:
            self.db.execute(
                "UPDATE messages SET status=? WHERE conversation_id=? AND id=? AND role='user'",
                (status, key, message_id),
            )

    def close(self):
        self.db.close()
