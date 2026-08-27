import pytest

from iguat_mcp.api import ApiError
from iguat_mcp.service import IguatService, QueryError, normalize_schedule


def test_normalize_schedule_grid_and_metadata():
    result = normalize_schedule(
        {
            "data": {
                "W1": {"J1": [{"kcmc": "安全工程导论", "room": "明志楼101", "JS_XM1": "张老师", "JCINFO": "1-2"}]}
            },
            "updateTime": "2026-01-01 10:00:00",
        },
        term="20251",
        week=1,
    )
    assert result["courses"] == [{
        "course_name": "安全工程导论",
        "building": "明志楼",
        "room": "",
        "teacher": "张老师",
        "weekday": 1,
        "period": "1-2",
        "period_code": 1,
        "week": 1,
    }]
    assert result["updateTime"] == "2026-01-01 10:00:00"


def test_normalize_schedule_does_not_copy_identity_fields():
    result = normalize_schedule(
        {"W1": {"J1": [{"kcmc": "课程", "xh": "123", "name": "张三", "bj": "安工2601"}]}},
        term="20251",
        week=1,
    )
    assert "xh" not in result
    assert "name" not in result
    assert "bj" not in result


def test_normalize_schedule_real_flat_kcap_records():
    result = normalize_schedule(
        {
            "data": [
                {
                    "kcmc": "软件工程导论",
                    "room": "明志楼101",
                    "jsXm1": "李老师",
                    "week": "1",
                    "jcinfo": "1-2",
                    "skzc": "1-16",
                },
                {
                    "kcmc": "只在第八周",
                    "room": "探天楼201",
                    "jsXm1": "王老师",
                    "week": 2,
                    "jcinfo": "3-4",
                    "skzc": "8",
                    "xh": "private-id",
                },
            ]
        },
        term="20251",
        week=5,
    )
    assert result["courses"] == [{
        "course_name": "软件工程导论",
        "building": "明志楼",
        "room": "",
        "teacher": "李老师",
        "weekday": 1,
        "period": "1-2",
        "period_code": 1,
        "week": 5,
    }]


def test_normalize_schedule_prefers_explicit_weekday_over_legacy_week_field():
    result = normalize_schedule(
        {
            "data": [{
                "kcmc": "星期二课程",
                "room": "明志楼101",
                "week": "1-16",
                "xq": "2",
                "jcinfo": "3-4",
                "skzc": "1-16",
            }]
        },
        term="20251",
        week=5,
    )
    assert result["courses"][0]["weekday"] == 2


def test_normalize_schedule_recognizes_building_without_lou_suffix():
    result = normalize_schedule(
        {"data": [{"kcmc": "课程", "room": "明志211", "week": 1, "jcinfo": "1-2"}]},
        term="20251",
        week=1,
    )
    assert result["courses"][0]["building"] == "明志楼"


def test_normalize_schedule_preserves_early_study_section_code():
    result = normalize_schedule(
        {"data": [{"kcmc": "早自习", "room": "明志211", "week": 1, "jcinfo": "21"}]},
        term="20251",
        week=1,
    )
    assert result["courses"][0]["period_code"] == 21


async def test_xnxq_marks_current_and_next_term():
    service = IguatService(FakeApi())
    info = await service.xnxq()
    assert info["current_term"]["code"] == "20251"
    assert info["current_term"]["dm"] == "20251"
    assert info["next_term"] is None
    assert info["terms"][0]["name"] == "2025-2026-1"


class FakeApi:
    def __init__(self):
        self.calls = []

    async def request(self, zone, method, path, *, params=None, data=None):
        self.calls.append((zone, method, path, params, data))
        if path == "/service/kingosoft/public/getXlXnxq":
            return [{"dm": "20251", "mc": "2025-2026-1", "dqxq": "1"}]
        if path == "/service/ClassKcap/getZxNj":
            return [{"nj": "2026"}, {"nj": "2025"}]
        if path == "/service/ClassKcap/getYx":
            return [{"JGDM": "01", "ZWMC": "安全工程学院"}]
        if path == "/service/ClassKcap/getClass":
            if data["nj"] == "2026":
                return []
            return [{"USER_DM": "AQ2501", "BJMC": "安全工程2501", "ZYMC": "安全工程", "YXMC": "安全工程学院"}]
        if path == "/service/ClassKcap/v2/Kcap":
            return {"W1": {"J1": [{"kcmc": "课程", "room": "探天楼101"}], "J2": [{"kcmc": "课程2", "room": "探天楼102"}], "J3": [{"kcmc": "课程3", "room": "明志楼201"}]}}
        if path == "/service/TaKcap/QueryStudent":
            return [{"name": "张三", "xh": "20250001", "nj": "2025", "bj": "安全工程2501"}]
        if path == "/service/TaKcap/v2/Kcap":
            return {"data": {"W1": {"J1": [{"kcmc": "个人课程", "room": "飞天楼101"}]}}}
        raise AssertionError(path)


class NextTermApi(FakeApi):
    async def request(self, zone, method, path, *, params=None, data=None):
        if path == "/service/kingosoft/public/getXlXnxq":
            return [
                {"dm": "20252", "mc": "2025-2026-2"},
                {"dm": "20251", "mc": "2025-2026-1", "dqxq": "1"},
            ]
        return await super().request(zone, method, path, params=params, data=data)


class SlowGradeApi(FakeApi):
    async def request(self, zone, method, path, *, params=None, data=None):
        if path == "/service/ClassKcap/getZxNj":
            raise ApiError("上游接口请求超时（已重试 1 次）")
        return await super().request(zone, method, path, params=params, data=data)


class SoftwareFallbackApi(SlowGradeApi):
    async def request(self, zone, method, path, *, params=None, data=None):
        if path == "/service/ClassKcap/getYx":
            return [{"JGDM": "02", "ZWMC": "计算机科学与工程学院"}]
        if path == "/service/ClassKcap/getClass":
            if data["nj"] == "2026":
                return []
            return [{
                "USER_DM": "SW2501",
                "BJMC": "2025软件1班",
                "ZYMC": "软件工程",
                "YXMC": "计算机科学与工程学院",
            }]
        return await super().request(zone, method, path, params=params, data=data)


class MeasurementAliasApi(FakeApi):
    async def request(self, zone, method, path, *, params=None, data=None):
        if path == "/service/ClassKcap/getYx":
            return [{"JGDM": "03", "ZWMC": "电子信息与自动化学院"}]
        if path == "/service/ClassKcap/getClass":
            return [{
                "USER_DM": "CK2501",
                "BJMC": "2025测控1班",
                "ZYMC": "测控技术与仪器",
                "YXMC": "电子信息与自动化学院",
            }]
        return await super().request(zone, method, path, params=params, data=data)


async def test_get_xnxq_can_select_next_published_term():
    service = IguatService(NextTermApi())
    info = await service.get_xnxq(term="20252")
    assert info["current_term"]["code"] == "20251"
    assert info["next_term"]["code"] == "20252"
    assert info["selected_term"]["code"] == "20252"
    assert await service.resolve_term("next") == "20252"


async def test_study_stage_terms_use_published_term_names_and_grade():
    service = IguatService(NextTermApi())
    info = await service.get_xnxq(grade="2025")
    stages = {item["code"]: item["study_stage"] for item in info["terms"]}
    assert stages == {"20252": "大一下", "20251": "大一上"}
    assert await service.resolve_term("大一上", grade="2025") == "20251"
    with pytest.raises(QueryError):
        await service.resolve_term("大一上")


async def test_search_classes_with_explicit_grade_skips_slow_grade_metadata():
    api = SlowGradeApi()
    result = await IguatService(api).search_classes("安全工程", grade="2025")
    assert result["classes"]
    assert not any(call[2] == "/service/ClassKcap/getZxNj" for call in api.calls)


async def test_search_classes_falls_back_to_recent_grades_when_metadata_times_out():
    result = await IguatService(SlowGradeApi()).search_classes("安全工程")
    assert result["grade"] == "2025"


async def test_known_major_uses_recent_grades_without_slow_metadata_endpoint():
    api = SoftwareFallbackApi()
    result = await IguatService(api).search_classes("软件工程")
    assert result["grade"] == "2025"
    assert result["classes"][0]["class_code"] == "SW2501"
    assert not any(call[2] == "/service/ClassKcap/getZxNj" for call in api.calls)


async def test_major_alias_is_normalized_before_strict_upstream_matching():
    result = await IguatService(SoftwareFallbackApi()).search_classes("软工")
    assert result["grade"] == "2025"
    assert result["classes"][0]["major"] == "软件工程"


async def test_measurement_major_alias_is_normalized_before_matching():
    result = await IguatService(MeasurementAliasApi()).search_classes("测控", grade="2025")
    assert result["classes"][0]["class_code"] == "CK2501"
    assert result["classes"][0]["major"] == "测控技术与仪器"


def test_schedule_redacts_full_teacher_and_room_number():
    result = normalize_schedule(
        {"data": [{"kcmc": "课程", "room": "探天楼201", "teacher": "王小明", "week": 1, "jcinfo": "1-2"}]},
        term="20251",
        week=1,
    )
    course = result["courses"][0]
    assert course["building"] == "探天楼"
    assert course["room"] == ""
    assert course["teacher"] == "王老师"
    assert "王小明" not in str(result)
    assert "201" not in str(result)


def test_schedule_reduces_non_lou_room_to_building_name():
    result = normalize_schedule(
        {"data": [{"kcmc": "课程", "room": "启天B121", "teacher": "张三、李四", "week": 1, "jcinfo": "1-2"}]},
        term="20251",
        week=1,
    )
    course = result["courses"][0]
    assert course["building"] == "启天楼"
    assert course["room"] == ""
    assert course["teacher"] == "张老师、李老师"


async def test_major_lookup_falls_back_and_counts_buildings():
    service = IguatService(FakeApi())
    result = await service.infer_major_campus("安全工程", week=1)
    assert result["grade"] == "2025"
    assert result["campus"] == "南校区"
    assert result["building_counts"] == {"探天楼": 2, "明志楼": 1}
    assert result["evidence"][0]["schedule"]["courses"][0]["building"] == "探天楼"


async def test_class_schedule_caches_normalized_result_by_class_term_week():
    api = FakeApi()
    service = IguatService(api)

    first = await service.class_schedule("AQ2501", term="20251", week=1, grade="2025")
    second = await service.class_schedule("AQ2501", term="20251", week=1, grade="2025")

    kcap_calls = [call for call in api.calls if call[2] == "/service/ClassKcap/v2/Kcap"]
    assert len(kcap_calls) == 1
    assert first.get("cached") is None
    assert second["cached"] is True
    assert second["class_code"] == "AQ2501"
    assert second["grade"] == "2025"

    # A caller cannot mutate the object held by the service cache.
    second["courses"].clear()
    third = await service.class_schedule("AQ2501", term="20251", week=1)
    assert third["courses"]


async def test_class_schedule_rejects_unsafe_class_code():
    service = IguatService(FakeApi())
    with pytest.raises(QueryError, match="class_code 格式无效"):
        await service.class_schedule("AQ/2501", term="20251", week=1)


async def test_major_lookup_with_requested_grade_falls_back_to_older_grade():
    service = IguatService(FakeApi())
    result = await service.infer_major_campus("安全工程", grade="2026", week=1)
    assert result["grade"] == "2025"


async def test_ta_schedule_is_redacted():
    service = IguatService(FakeApi())
    result = await service.ta_schedule("20250001")
    assert result["courses"][0]["building"] == "飞天楼"
    assert result["privacy"]["identity_fields_removed"] is True
    assert not any(key in result for key in ("name", "xh", "nj", "bj"))


async def test_ta_name_ambiguity_does_not_leak_matches():
    api = FakeApi()

    async def ambiguous(*args, **kwargs):
        if kwargs.get("data") == {"key": "张三"}:
            return [{"name": "张三", "xh": "1"}, {"name": "张三", "xh": "2"}]
        return await FakeApi.request(api, *args, **kwargs)

    api.request = ambiguous
    with pytest.raises(QueryError, match="查询不唯一"):
        await IguatService(api).ta_schedule("张三")
