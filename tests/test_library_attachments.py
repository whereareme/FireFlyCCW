import threading

import pytest

from fireflyccw.writing.library_attachments import duplicate_report
from fireflyccw.writing.library_store import open_library_store


def test_primary_choice_and_duplicate_report(tmp_path):
    def attach(name, contents):
        file = tmp_path / name
        file.write_bytes(contents)
        return store.add_attachment(paper, str(file), copy_file=False)["id"]

    with open_library_store(tmp_path) as store:
        paper = store.add_item("Example: Study", doi="10.1234/ABC")["id"]
        extra = attach("supplement.pdf", b"extra")
        main = attach("main.pdf", b"paper")
        copy = attach("SI-2.pdf", b"extra")
        assert store.get_item(paper)["primary_attachment_id"] == main
        other = store.add_item("Different", doi="https://doi.org/10.1234/abc")["id"]
        title_match = store.add_item("EXAMPLE study")["id"]
        store.trash_item(store.add_item("Example Study")["id"])
        with pytest.raises(ValueError):
            store.set_primary_attachment(other, copy)
        store.set_primary_attachment(paper, copy)

    with open_library_store(tmp_path) as store:
        assert store.list_attachments(paper)[0]["id"] == copy
        report = duplicate_report(store, paper, threading.Event())
        assert report["duplicates"] == [[copy, extra]]
        assert {row["id"] for row in report["matches"]} == {other, title_match}
        assert store.set_primary_attachment(paper)["primary_attachment_id"] == main
        store.set_primary_attachment(paper, extra)
        store.delete_attachment(extra)
        assert store.get_item(paper)["primary_attachment_id"] == main
        assert not store.db.execute("SELECT * FROM primary_attachments").fetchall()

        paper = store.add_item("Publisher filename", doi="10.1234/s41467-025-66869-4")["id"]
        attach("unknown.pdf", b"extra")
        main = attach("s41467-025-66869-4.pdf", b"paper")
        assert store.get_item(paper)["primary_attachment_id"] == main
