from ghostcursor.workspace import lessons


def test_lessons_are_kept_newest_first_once_each(tmp_path):
    path = tmp_path / "l.jsonl"
    lessons.record("powerpnt.exe", "Click Fade", "blocked", path=path)
    lessons.record("excel.exe", "Click Merge", "blocked", path=path)
    lessons.record("powerpnt.exe", "click fade", "blocked", path=path)
    rows = lessons.recent(path=path)
    assert [r["app"] for r in rows] == ["powerpnt.exe", "excel.exe"]
    assert "Click Merge" in lessons.as_text(rows[1])
    lessons.record("x", "   ", "blocked", path=path)
    assert len(lessons.recent(path=path)) == 2
