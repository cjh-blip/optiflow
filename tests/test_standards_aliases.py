"""判据表的「别名看得见」契约（`optiflow.algo.standards`）。

来由：用户 2026-12-08 指出「视频会议室和会议室这些标准都不同」。当时 `ROOM_TYPE_ALIASES`
把两者都指向 `meeting_room`，等于用会议室的 300 lx 顶替了视频会议室的 750 lx。现在按
GB/T 50034-2024 表 5.3.2（原 PDF 第 37 页）拆成两个键，并留下两层保证：

1. **数值**：视频会议室 750 lx（会议室的 2.5 倍），UGR 19 / U₀ 0.60 / Ra 80 与会议室相同；
   LPD 不另造，取「普通办公室、会议室」那组的现行/目标值，`sources` 里写明表内没有单列。
2. **机制**：查表能说出「是经别名查到的」，且「源标签是另一种房间」的折叠会被
   `lossy_aliases()` 列出来——这一层折叠会把错误藏进一张看起来合规的报告里，所以不许静默。
"""
from __future__ import annotations

from optiflow.algo import standards


def test_video_conference_is_its_own_room_type_now():
    """视频会议室 ≠ 会议室：两条查出来的不是同一个对象，照度 750 vs 300。"""
    video = standards.lookup("视频会议室")
    meeting = standards.lookup("会议室")
    assert video is not None and meeting is not None
    assert video is not meeting
    assert video.key == "video_conference" and meeting.key == "meeting_room"
    assert (video.illuminance_lux, meeting.illuminance_lux) == (750, 300)
    # UGR / U₀ / Ra 与会议室相同（表 5.3.2 这两行只差照度）
    assert (video.ugr_limit, video.u0_limit, video.ra_limit) == (19, 0.60, 80)
    # LPD 不另造数：取「普通办公室、会议室」那组，且出处里写明表内无单列
    assert (video.lpd_current, video.lpd_target) == (meeting.lpd_current, meeting.lpd_target)
    assert "未单列" in video.sources["lpd_target"]


def test_video_conference_cites_the_page_and_has_no_vertical_requirement():
    """出处要能回查（带页码，且是 1-based 的 37 页）；该标准全篇没有视频会议室的垂直照度条款。"""
    video = standards.lookup("video_conference")
    assert video is not None
    assert "第 37 页" in video.sources["illuminance"]
    assert "5.3.2" in video.sources["illuminance"]
    assert "p36" not in video.sources["illuminance"]     # 0-based 索引 36 会把页码写错一页
    assert not [f for f in video.__dataclass_fields__ if "vertical" in f]


def test_lookup_detail_reports_key_and_alias_paths():
    direct = standards.lookup_detail("video_conference")
    assert direct["via"] == "key" and direct["key"] == "video_conference"
    assert direct["standard"] is standards.ROOM_STANDARDS["video_conference"]

    alias = standards.lookup_detail("视频会议室")
    assert alias["via"] == "alias" and alias["key"] == "video_conference"
    assert alias["standard"] is standards.ROOM_STANDARDS["video_conference"]

    assert standards.lookup_detail("会议室")["key"] == "meeting_room"


def test_nothing_is_lossy_after_the_split():
    """拆开之后这两个别名都不该再算「有损」——它们是各归各的。"""
    assert standards.lossy_aliases() == {}
    assert standards.lookup_detail("视频会议室")["lossy"] is False
    assert standards.lookup_detail("会议室")["lossy"] is False


def test_lossy_mechanism_still_reports_a_collapse(monkeypatch):
    """机制没被拆表带走：再出现「两种房间折成一个键」，`lossy_aliases()` 必须立刻能列出。"""
    monkeypatch.setitem(standards.LOSSY_ALIASES, "会议室", "测试用：假装它被折进了别的房间")
    listed = standards.lossy_aliases()
    assert listed["会议室"]["key"] == "meeting_room"
    assert listed["会议室"]["label"] == standards.ROOM_STANDARDS["meeting_room"].label
    assert listed["会议室"]["why"]
    assert standards.lookup_detail("会议室")["lossy"] is True
    assert "折进" in standards.lookup_detail("会议室")["note"]


def test_spelling_variants_are_not_lossy():
    """近义/拼写变体（走道→走廊等）本来就是同一套判据，不该被标成有损。"""
    for label in ("走道", "营业厅", "普通办公室", "设计室", "办公室", "会议室"):
        assert standards.lookup_detail(label)["lossy"] is False, label


def test_lookup_keeps_old_behaviour_and_never_substitutes():
    assert standards.lookup("会议室") is standards.ROOM_STANDARDS["meeting_room"]
    assert standards.lookup(None) is None
    assert standards.lookup("") is None
    assert standards.lookup("太空舱") is None          # 没收录就是没收录，不拿最像的顶
    assert standards.lookup_detail("太空舱")["standard"] is None
    assert standards.lookup_detail(None)["via"] is None


def test_other_standards_numbers_untouched():
    """拆表只加视频会议室一条，别的房间一格都不许动。"""
    meeting = standards.ROOM_STANDARDS["meeting_room"]
    assert (meeting.illuminance_lux, meeting.u0_limit, meeting.ugr_limit) == (300, 0.60, 19)
    assert standards.ROOM_STANDARDS["office"].illuminance_lux == 300
    assert standards.ROOM_STANDARDS["office_high"].illuminance_lux == 500
    assert standards.ROOM_STANDARDS["service_hall"].illuminance_lux == 300
