import json

from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.companion_memory import record_companion_habit_observation
from fireflyccw.memory.companion_store import CompanionObservationStore


def test_legacy_json_is_migrated_and_mirrored(tmp_path):
    path = tmp_path / "memory" / "companion_habits.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"coding": {"count": 2, "last_seen": 100.0, "written_count": 0}}), encoding="utf-8")

    with CompanionObservationStore(tmp_path) as store:
        habit = store.get_habit("coding")
        observations = store.list_observations("coding")

    assert habit["observation_count"] == 2
    assert habit["first_seen"] == 100.0
    assert habit["last_seen"] == 100.0
    assert len(observations) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["coding"]["count"] == 2


def test_observations_keep_a_traceable_history_and_promote_at_threshold(tmp_path):
    for timestamp in (1000, 1601, 2202):
        result = record_companion_habit_observation(
            tmp_path, process_name="code.exe", topic="代码", now=timestamp, min_count=3
        )

    assert result["count"] == 3
    assert result["nodes"] == 1
    with CompanionObservationStore(tmp_path) as store:
        habit = store.get_habit("coding")
        observations = store.list_observations("coding")

    assert habit["observation_count"] == 3
    assert habit["first_seen"] == 1000.0
    assert habit["last_seen"] == 2202.0
    assert habit["written_count"] == 3
    assert habit["promotion_threshold"] == 6
    assert [row["observed_at"] for row in observations] == [1000.0, 1601.0, 2202.0]


def test_sensitive_observations_are_not_written(tmp_path):
    result = record_companion_habit_observation(
        tmp_path, process_name="powershell.exe", topic="代码", now=1000
    )
    assert result["reason"] == "sensitive_context"
    assert not (tmp_path / "memory" / "companion_memory.sqlite").exists()


def test_suppressed_habit_cannot_be_reactivated_or_promoted(tmp_path):
    with CompanionObservationStore(tmp_path) as store:
        store.record_observation(
            "coding", node_type="core_profile", label="常做代码开发", summary="观察",
            observed_at=1, cooldown_seconds=0, min_count=1,
        )
        store.mark_suppressed("coding", now=2)

    result = record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", now=1000, min_count=1, cooldown_seconds=0
    )
    assert result["reason"] == "suppressed"
    with CompanionObservationStore(tmp_path) as store:
        habit = store.get_habit("coding")
        assert habit["status"] == "suppressed"
        assert habit["observation_count"] == 1
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.db.execute(
            "SELECT count(*) AS n FROM memory_nodes WHERE label='常做代码开发'"
        ).fetchone()["n"] == 0


def test_cooldown_and_duplicate_do_not_change_observation_or_mirror(tmp_path):
    with CompanionObservationStore(tmp_path) as store:
        args = dict(node_type="core_profile", label="常做开发", summary="观察", min_count=2)
        store.record_observation("coding", **args, observed_at=0)
        before = store.get_habit("coding")
        for at, cooldown in ((0, 0), (599, 600)):
            result = store.record_observation("coding", **{**args, "summary": "不应写入"},
                                              observed_at=at, cooldown_seconds=cooldown)
            assert result["skipped"] and result["count"] == 1
            assert store.get_habit("coding") == before
        assert store.record_observation("coding", **args, observed_at=600)["should_promote"]
        assert len(store.list_observations("coding")) == 2
        assert json.loads(store.legacy_path.read_text(encoding="utf-8"))["coding"]["count"] == 2
