from __future__ import annotations

import asyncio
import copy
import os
import re
import time
from collections import Counter
from typing import Any

from .api import ApiClient, ApiError


class QueryError(ValueError):
    pass


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


_MAJOR_ALIASES = {
    "软工": "软件工程",
    "软工专业": "软件工程",
    "测控": "测控技术与仪器",
    "测控专业": "测控技术与仪器",
}


def _normalize_major(value: str) -> str:
    """Normalize only explicitly supported short names before strict API matching."""
    cleaned = re.sub(r"\s+", "", _text(value))
    return _MAJOR_ALIASES.get(cleaned, cleaned)


def _teacher_label(value: Any) -> str:
    """Return surname-only teacher labels and never expose the upstream name."""
    labels: list[str] = []
    for part in re.split(r"[,，、/;；]+", _text(value)):
        part = re.sub(r"[（(].*?[）)]", "", part).strip()
        part = re.sub(r"(?:老师|教授|讲师|博士)$", "", part).strip()
        if not part:
            continue
        label = f"{part[0]}老师"
        if label not in labels:
            labels.append(label)
    return "、".join(labels)


def _first(record: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(record.get(key))
        if value:
            return value
    return ""


def _records(value: Any) -> list[dict[str, Any]]:
    """Unwrap the list-shaped responses used by the Kingosoft endpoints."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []
    for key in ("data", "rows", "records", "list", "items"):
        nested = value.get(key)
        if isinstance(nested, list):
            return [item for item in nested if isinstance(item, dict)]
    # A single record is useful for a one-item endpoint, but a Wn/Jn schedule
    # object is not a record list.
    if any(re.fullmatch(r"W\d+", str(key)) for key in value):
        return []
    return [value]


def _term_code(item: dict[str, Any]) -> str:
    return _first(item, "dm", "DM", "xnxq", "XNXQ", "term", "code")


def _term_name(item: dict[str, Any]) -> str:
    return _first(item, "mc", "MC", "xnxqDesc", "XNXQMC", "termName", "name")


def _is_current_term(item: dict[str, Any]) -> bool:
    value = _first(item, "dqxq", "DQXQ", "current", "isCurrent").lower()
    return value in {"1", "true", "yes", "y", "当前", "本学期"}


def _term_view(item: dict[str, Any]) -> dict[str, Any]:
    code = _term_code(item)
    name = _term_name(item)
    current = _is_current_term(item)
    return {
        # Keep both source-compatible names (dm/mc/dqxq) and descriptive names
        # so an Agent can select a future term without knowing this adapter's
        # internal vocabulary.
        "code": code,
        "dm": code,
        "name": name,
        "mc": name,
        "current": current,
        "dqxq": "1" if current else "0",
        "start_date": _first(item, "startDate", "KSRQ", "ksrq"),
        "end_date": _first(item, "endDate", "JSRQ", "jsrq"),
    }


_STUDY_YEAR_NUMBERS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _grade_year(value: str) -> int:
    digits = _normalize_grade(value)
    year = int(digits)
    return 2000 + year if year < 100 else year


def _academic_term_identity(item: dict[str, Any]) -> tuple[int, int] | None:
    name = _term_name(item)
    year_match = re.search(r"(20\d{2})\D+(20\d{2})", name)
    if not year_match:
        return None
    semester = 0
    if "第一学期" in name:
        semester = 1
    elif "第二学期" in name:
        semester = 2
    else:
        semester_match = re.search(r"(?:^|[-_/\s])([12])\s*$", name)
        if semester_match:
            semester = int(semester_match.group(1))
    return (int(year_match.group(1)), semester) if semester else None


def _study_stage(item: dict[str, Any], grade: str) -> str:
    identity = _academic_term_identity(item)
    if identity is None:
        return ""
    academic_year, semester = identity
    study_year = academic_year - _grade_year(grade) + 1
    numeral = next((name for name, value in _STUDY_YEAR_NUMBERS.items() if value == study_year), "")
    return f"大{numeral}{'上' if semester == 1 else '下'}" if numeral else ""


def _study_stage_target(value: str, grade: str | None) -> tuple[int, int] | None:
    match = re.fullmatch(r"大([一二三四五六1-6])([上下])(?:学期)?", value.strip())
    if not match:
        return None
    if not grade:
        raise QueryError("使用大一上/大一下等学期表达时必须同时提供 grade")
    study_year = int(match.group(1)) if match.group(1).isdigit() else _STUDY_YEAR_NUMBERS[match.group(1)]
    return _grade_year(grade) + study_year - 1, 1 if match.group(2) == "上" else 2


def _term_parts(term: str) -> tuple[str, str]:
    cleaned = term.strip()
    if not re.fullmatch(r"\d{5,}", cleaned):
        raise QueryError("term 必须使用教务系统学期代码，例如 20251")
    return cleaned[:4], cleaned[4:]


def _normalize_grade(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if not digits:
        raise QueryError("grade 不能为空")
    return digits


def _unwrap_schedule(payload: Any) -> tuple[Any, dict[str, Any]]:
    metadata: dict[str, Any] = {}
    current = payload
    # The API client normally removes the outer wrapper, while some timetable
    # responses still contain an inner {data, updateTime, serverTime} object.
    for _ in range(3):
        if not isinstance(current, dict):
            break
        metadata.update({key: current[key] for key in ("updateTime", "serverTime") if key in current})
        nested = current.get("data")
        if not isinstance(nested, (dict, list)):
            break
        current = nested
    return current, metadata


def _weekday(value: Any) -> int | None:
    text = _text(value)
    if not text:
        return None
    names = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
    for name, number in names.items():
        if name in text:
            return number
    match = re.fullmatch(r"\s*([1-7])\s*", text)
    return int(match.group(1)) if match else None


def _week_in_range(value: Any, week: int) -> bool:
    """Check a teaching-week expression such as ``1-5,7-14``."""
    text = _text(value)
    if not text:
        return True
    for part in re.split(r"[,，;；]", text):
        numbers = [int(item) for item in re.findall(r"\d+", part)]
        if len(numbers) == 1 and week == numbers[0]:
            return True
        if len(numbers) >= 2 and min(numbers[0], numbers[1]) <= week <= max(numbers[0], numbers[1]):
            return True
    # Unknown non-empty expressions should not make an otherwise valid API
    # response disappear.  The endpoint already receives zc=week.
    return not bool(re.search(r"\d", text))


def _period_label(item: dict[str, Any], period: int) -> str:
    label = _first(item, "JCINFO", "jcinfo", "period", "periodName", "jcz", "JCZ")
    if label:
        return label
    analysis = _first(item, "jcanalyse", "JCANALYSE", "jcAnalyse")
    numbers = re.findall(r"\d+", analysis)
    if len(numbers) >= 2:
        return f"{numbers[0]}-{numbers[-1]}"
    if numbers:
        return numbers[0]
    return str(period)


def _period_code(item: dict[str, Any], fallback: int) -> int | None:
    """Return the upstream section code; values above 20 denote morning study."""
    for key in ("period_code", "periodCode", "jcdm", "JCDM", "jcanalyse", "JCANALYSE"):
        value = _text(item.get(key))
        numbers = [int(number) for number in re.findall(r"\d+", value)]
        if len(numbers) == 1:
            return numbers[0]
        if numbers:
            return numbers[0]
    label = _first(item, "JCINFO", "jcinfo", "period", "periodName")
    label_numbers = [int(number) for number in re.findall(r"\d+", label)]
    if label_numbers:
        return label_numbers[0]
    return fallback if fallback > 0 else None


def _building_name(value: str) -> str:
    """Reduce a teaching location to a stable building-level label."""
    text = _text(value)
    for marker, known in (("探天", "探天楼"), ("飞天", "飞天楼"), ("明志", "明志楼"), ("启天", "启天楼")):
        if marker in text:
            return known
    match = re.search(r"([A-Za-z\u4e00-\u9fff]{2,12}楼)", text)
    if match:
        return match.group(1)
    venue = re.search(r"([\u4e00-\u9fff]{0,8}校区[\u4e00-\u9fff]{1,12}(?:场|馆|中心|基地))", text)
    if venue:
        return venue.group(1)
    cleaned = re.sub(r"[-#\s]?[A-Za-z]?\d+(?:[-/#]\d+)?(?:室|号房?)?$", "", text).strip()
    if cleaned.endswith(("楼", "馆", "场", "中心", "基地")):
        return cleaned
    if cleaned != text and re.fullmatch(r"[\u4e00-\u9fff]{2,6}", cleaned):
        return f"{cleaned}楼"
    return text if not re.search(r"\d", text) and text.endswith(("楼", "馆", "场", "中心", "基地")) else ""


def _course(item: dict[str, Any], *, weekday: int, period: int, week: int) -> dict[str, Any]:
    room = _first(item, "room", "ROOM", "skdd", "SKDD", "roomName", "skddM")
    building = _first(item, "building", "buildingName", "jxl", "JXL", "building_name") or room
    return {
        "course_name": _first(item, "kcmc", "KCMC", "courseName"),
        "building": _building_name(building),
        # Room numbers and full teacher names are deliberately not part of the
        # public MCP result. Keep the stable key for schema compatibility.
        "room": "",
        "teacher": _teacher_label(_first(item, "teacher", "teacherName", "JS_XM1", "jsXm1", "jsxm1", "jsxm")),
        "weekday": weekday,
        "period": _period_label(item, period),
        "period_code": _period_code(item, period),
        "week": week,
    }


def normalize_schedule(payload: Any, *, term: str, week: int) -> dict[str, Any]:
    grid, metadata = _unwrap_schedule(payload)
    courses: list[dict[str, Any]] = []

    # Current Kingosoft Kcap responses are a flat array.  `zc` is sent to the
    # endpoint, but filtering skzc here also handles upstream responses that
    # include the whole term.
    flat_records = _records(grid)
    if flat_records:
        for item in flat_records:
            if not _week_in_range(_first(item, "skzc", "SKZC", "teachingWeeks", "weeks"), week):
                continue
            # Newer responses expose the weekday as xq/weekday. Older mocks
            # use week for that field, so keep it as a final compatibility
            # fallback instead of letting it override an explicit xq value.
            day = None
            for day_key in ("weekday", "WEEKDAY", "xq", "XQ", "day", "DAY", "week", "WEEK"):
                day = _weekday(item.get(day_key))
                if day is not None:
                    break
            if day is None:
                continue
            courses.append(_course(item, weekday=day, period=0, week=week))

    # Older/mocked responses expose W1/J1 cells.
    if isinstance(grid, dict):
        for day in range(1, 8):
            day_data = grid.get(f"W{day}")
            if not isinstance(day_data, dict):
                continue
            for period in range(0, 14):
                entries = day_data.get(f"J{period}")
                if isinstance(entries, dict):
                    entries = [entries]
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    courses.append(_course(item, weekday=day, period=period, week=week))
    return {"term": term, "week": week, "courses": courses, **metadata}


class IguatService:
    def __init__(
        self,
        api: ApiClient,
        max_major_classes: int = 20,
        *,
        schedule_cache_ttl: float | None = None,
        schedule_cache_max_entries: int = 256,
    ):
        self.api = api
        self.max_major_classes = max_major_classes
        # ApiClient already caches the raw GET response.  Keep a second,
        # normalized cache here so repeated MCP calls do not re-resolve the
        # term or re-normalize the same class/week payload.  This also makes
        # direct MCP clients benefit from the same class timetable cache as
        # the Baike HTTP adapter.
        if schedule_cache_ttl is None:
            schedule_cache_ttl = getattr(getattr(api, "settings", None), "cache_ttl", 600)
        try:
            self.schedule_cache_ttl = max(0.0, float(schedule_cache_ttl))
        except (TypeError, ValueError):
            self.schedule_cache_ttl = 600.0
        try:
            self.schedule_cache_max_entries = max(1, int(schedule_cache_max_entries))
        except (TypeError, ValueError):
            self.schedule_cache_max_entries = 256
        self._schedule_cache: dict[tuple[str, str, int], tuple[float, dict[str, Any]]] = {}
        self._schedule_cache_lock = asyncio.Lock()

    async def _read_schedule_cache(self, key: tuple[str, str, int]) -> dict[str, Any] | None:
        if self.schedule_cache_ttl <= 0:
            return None
        async with self._schedule_cache_lock:
            entry = self._schedule_cache.get(key)
            if entry and entry[0] > asyncio.get_running_loop().time():
                # Never return the mutable object held by the cache.  MCP
                # wrappers and callers may append metadata to their result.
                result = copy.deepcopy(entry[1])
                result["cached"] = True
                return result
            if entry:
                self._schedule_cache.pop(key, None)
        return None

    async def _write_schedule_cache(self, key: tuple[str, str, int], value: dict[str, Any]) -> None:
        if self.schedule_cache_ttl <= 0:
            return
        now = asyncio.get_running_loop().time()
        async with self._schedule_cache_lock:
            self._schedule_cache[key] = (now + self.schedule_cache_ttl, copy.deepcopy(value))
            if len(self._schedule_cache) > self.schedule_cache_max_entries:
                oldest = min(self._schedule_cache, key=lambda item: self._schedule_cache[item][0])
                self._schedule_cache.pop(oldest, None)

    @staticmethod
    def _college_hint(major: str) -> str | None:
        # These stable mappings avoid querying every college when the caller
        # omitted an optional college filter.  The API still remains the source
        # of truth: the hint is used only when that code is present in getYx.
        hints = {
            "软件工程": "02",
        }
        for name, code in hints.items():
            if name in major:
                return code
        return None

    async def terms(self) -> list[dict[str, Any]]:
        data = await self.api.request("main", "GET", "/service/kingosoft/public/getXlXnxq")
        return _records(data)

    async def xnxq(self) -> dict[str, Any]:
        """Return all available terms and identify current and next terms."""
        available = [item for item in await self.terms() if _term_code(item)]
        views = [_term_view(item) for item in available]
        current = next((item for item in views if item["current"]), None)
        if current is None and views:
            # Some deployments omit dqxq for newly published calendars. Keep
            # current_term and get_xnxq consistent by treating the first API
            # record as the fallback current entry.
            current = views[0]
        current_code = current["code"] if current else ""
        current_number = int(current_code) if current_code.isdigit() else -1
        future = sorted(
            (item for item in views if item["code"].isdigit() and item["code"] != current_code and int(item["code"]) > current_number),
            key=lambda item: int(item["code"]),
        )
        next_term = future[0] if future else None
        return {"terms": views, "current_term": current, "next_term": next_term}

    async def get_xnxq(self, term: str | None = None, grade: str | None = None) -> dict[str, Any]:
        """Return Xnxq terms with optional grade-relative study-stage labels."""
        result = await self.xnxq()
        if grade:
            normalized_grade = _normalize_grade(grade)
            for item in result["terms"]:
                item["study_stage"] = _study_stage(item, normalized_grade)
        if term:
            selected_code = await self.resolve_term(term, grade=grade)
            result["selected_term"] = next(
                (item for item in result["terms"] if item["code"] == selected_code),
                None,
            )
        return result

    async def current_term(self) -> dict[str, Any]:
        available = await self.terms()
        for item in available:
            if _is_current_term(item):
                return item
        if available:
            return available[0]
        raise QueryError("无法获取当前学期")

    async def resolve_term(self, term: str | None, *, grade: str | None = None) -> str:
        available = await self.terms()
        if not available:
            raise QueryError("教务系统没有返回可用学期")
        if term:
            cleaned = term.strip().lower()
            stage_target = _study_stage_target(cleaned, grade)
            if stage_target:
                for item in available:
                    if _academic_term_identity(item) == stage_target:
                        return _term_code(item)
                raise QueryError(f"教务系统没有发布 {term.strip()} 对应的学期")
            if cleaned in {"current", "当前", "本学期", "this", "this_term"}:
                return _term_code(await self.current_term())
            if cleaned in {"next", "下学期", "下个学期", "next_term"}:
                info = await self.xnxq()
                if info.get("next_term"):
                    return info["next_term"]["code"]
                raise QueryError("教务系统没有可用的下一个学期")
            for item in available:
                if _term_code(item) == term.strip():
                    return _term_code(item)
            raise QueryError("term 不在教务系统可用学期列表中")
        return _term_code(await self.current_term())

    async def _grade_values(self) -> list[str]:
        try:
            data = await self.api.request("main", "GET", "/service/ClassKcap/getZxNj")
        except ApiError as exc:
            # The grade metadata endpoint is intermittently slow while the
            # class endpoint remains available. Keep broad major/campus
            # queries usable with a short, configurable recent-cohort fallback.
            if "超时" not in str(exc).lower() and "timeout" not in str(exc).lower():
                raise
            data = [{"nj": value} for value in self._fallback_grades()]
        values = []
        for item in _records(data):
            value = _first(item, "nj", "NJ", "grade")
            if value and value not in values:
                values.append(value)
        return sorted(values, key=lambda value: int(re.sub(r"\D", "", value) or 0), reverse=True)

    @staticmethod
    def _fallback_grades() -> list[str]:
        configured = os.getenv("IGUAT_FALLBACK_GRADES", "").strip()
        if configured:
            values = [re.sub(r"\D", "", item) for item in configured.split(",")]
            return [value for value in values if value]
        current_year = time.localtime().tm_year
        return [str(current_year - offset) for offset in range(3)]

    async def search_classes(
        self,
        major: str,
        *,
        grade: str | None = None,
        college: str | None = None,
    ) -> dict[str, Any]:
        major = _normalize_major(major)
        if not major:
            raise QueryError("major 不能为空")
        college_data = await self.api.request("main", "GET", "/service/ClassKcap/getYx")
        colleges = _records(college_data)

        requested = _normalize_grade(grade) if grade else None
        # When the caller already supplied a grade, avoid the flaky metadata
        # endpoint entirely. The class endpoint accepts the grade directly.
        if requested or self._college_hint(major):
            # Known major-to-college mappings can use recent cohorts directly.
            # This avoids blocking on the optional grade metadata endpoint when
            # it is degraded; each candidate is still verified by getClass.
            grades = [{"nj": requested}]
            if not requested:
                grades = [{"nj": value} for value in self._fallback_grades()]
        else:
            try:
                grade_data = await self.api.request("main", "GET", "/service/ClassKcap/getZxNj")
                grades = _records(grade_data)
            except ApiError as exc:
                if "超时" not in str(exc).lower() and "timeout" not in str(exc).lower():
                    raise
                grades = [{"nj": value} for value in self._fallback_grades()]
        selected_grades = []
        for item in grades:
            actual = _first(item, "nj", "NJ", "grade")
            if not actual or requested and not (actual == requested or actual.endswith(requested) or requested.endswith(actual)):
                continue
            selected_grades.append(item)
        selected_grades.sort(
            key=lambda item: int(re.sub(r"\D", "", _first(item, "nj", "NJ", "grade")) or 0),
            reverse=True,
        )
        if not selected_grades:
            raise QueryError("没有找到对应年级")

        selected_colleges = colleges
        if college:
            needle = college.strip().lower()
            selected_colleges = [
                item for item in colleges
                if needle in _first(item, "JGDM", "jgdm", "dm").lower()
                or needle in _first(item, "ZWMC", "zWMC", "YXMC", "college").lower()
            ]
        else:
            hint = self._college_hint(major)
            hinted = [
                item for item in colleges
                if _first(item, "JGDM", "jgdm", "dm") == hint
            ] if hint else []
            if hinted:
                selected_colleges = hinted
        if not selected_colleges:
            raise QueryError("没有找到对应学院")

        for grade_item in selected_grades:
            grade_value = _first(grade_item, "nj", "NJ", "grade")
            responses = await asyncio.gather(*[
                self.api.request(
                    "main",
                    "POST",
                    "/service/ClassKcap/getClass",
                    data={"nj": grade_value, "yx": _first(college_item, "JGDM", "jgdm", "dm")},
                )
                for college_item in selected_colleges
            ])
            found: list[dict[str, Any]] = []
            seen_codes: set[str] = set()
            for response in responses:
                for item in _records(response):
                    haystack = " ".join(_text(item.get(key)) for key in ("ZYMC", "zymc", "BJMC", "bjmc", "YXMC", "yxmc")).lower()
                    if major.lower() not in haystack:
                        continue
                    user_code = _first(item, "USER_DM", "user_dm", "USERDM")
                    database_code = _first(item, "BJDM", "bjdm")
                    class_code = user_code or database_code
                    if not class_code or class_code in seen_codes:
                        continue
                    seen_codes.add(class_code)
                    found.append(
                        {
                            "class_code": class_code,
                            "user_dm": user_code,
                            "database_code": database_code,
                            "class_name": _first(item, "BJMC", "bjmc", "name"),
                            "major": _first(item, "ZYMC", "zymc", "major"),
                            "college": _first(item, "YXMC", "yxmc", "college"),
                            "grade": grade_value,
                        }
                    )
            if found:
                return {"grade": grade_value, "classes": found}
        return {"grade": None, "classes": []}

    async def class_schedule(self, class_code: str, *, term: str | None = None, week: int = 1, grade: str | None = None) -> dict[str, Any]:
        normalized_class_code = class_code.strip()
        normalized_grade = _normalize_grade(grade) if grade else None
        if not normalized_class_code:
            raise QueryError("class_code 不能为空")
        if len(normalized_class_code) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", normalized_class_code):
            raise QueryError("class_code 格式无效")
        if not 1 <= week <= 30:
            raise QueryError("week 必须在 1 到 30 之间")
        resolved_term = await self.resolve_term(term, grade=normalized_grade)
        cache_key = (normalized_class_code, resolved_term, week)
        cached = await self._read_schedule_cache(cache_key)
        if cached is not None:
            if normalized_grade:
                cached["grade"] = normalized_grade
            return cached
        xn, xq = _term_parts(resolved_term)
        payload = await self.api.request(
            "main", "GET", "/service/ClassKcap/v2/Kcap",
            params={"xn": xn, "xq": xq, "zc": week, "bjdm": normalized_class_code},
        )
        result = normalize_schedule(payload, term=resolved_term, week=week)
        result["class_code"] = normalized_class_code
        await self._write_schedule_cache(cache_key, result)
        if normalized_grade:
            result["grade"] = normalized_grade
        return result

    async def ta_schedule(self, query: str, *, term: str | None = None, week: int = 1) -> dict[str, Any]:
        query = query.strip()
        if not query:
            raise QueryError("query 不能为空")
        matches = await self.api.request("main", "POST", "/service/TaKcap/QueryStudent", data={"key": query})
        people = _records(matches)
        exact = [
            item for item in people
            if _first(item, "xh", "XH", "studentId") == query
            or _first(item, "name", "xm", "XM") == query
        ]
        if len(exact) != 1:
            if len(exact) > 1:
                raise QueryError("查询不唯一，请使用更精确的姓名或学号")
            raise QueryError("未找到对应人员")
        student_id = _first(exact[0], "xh", "XH", "studentId")
        student_grade = _first(exact[0], "nj", "NJ", "grade")
        resolved_term = await self.resolve_term(term, grade=student_grade or None)
        xn, xq = _term_parts(resolved_term)
        payload = await self.api.request(
            "main", "GET", "/service/TaKcap/v2/Kcap",
            params={"xn": xn, "xq": xq, "zc": week, "xh": student_id},
        )
        result = normalize_schedule(payload, term=resolved_term, week=week)
        result["privacy"] = {"identity_fields_removed": True}
        return result

    async def infer_major_campus(
        self,
        major: str,
        *,
        grade: str | None = None,
        term: str | None = None,
        week: int = 1,
    ) -> dict[str, Any]:
        major = _normalize_major(major)
        if not major:
            raise QueryError("major 不能为空")
        requested = _normalize_grade(grade) if grade else None
        if requested:
            available_grades = [requested] + [value for value in self._fallback_grades() if value != requested]
        elif self._college_hint(major):
            available_grades = self._fallback_grades()
        else:
            available_grades = await self._grade_values()
        if requested:
            preferred = [
                value for value in available_grades
                if value == requested or value.endswith(requested) or requested.endswith(value)
            ]
            # Keep the requested cohort first, then try every published cohort
            # from newest to oldest when the preferred cohort has no classes.
            available_grades = preferred + [value for value in available_grades if value not in preferred]
            if not preferred:
                available_grades.insert(0, requested)
        classes: dict[str, Any] = {"grade": None, "classes": []}
        evidence: list[dict[str, Any]] = []
        # Query newest first.  When a newer cohort has no classes or no usable
        # timetable for this term, continue with the previous cohort.
        for candidate_grade in available_grades:
            try:
                candidate = await self.search_classes(major, grade=candidate_grade)
            except QueryError:
                continue
            if not candidate.get("classes"):
                continue
            class_items = candidate["classes"][: self.max_major_classes]
            schedules = await asyncio.gather(
                *(self.class_schedule(item["class_code"], term=term, week=week, grade=candidate_grade) for item in class_items),
                return_exceptions=True,
            )
            candidate_evidence = [
                {"class": item, "schedule": schedule}
                for item, schedule in zip(class_items, schedules)
                if not isinstance(schedule, Exception) and schedule.get("courses")
            ]
            if candidate_evidence or not evidence:
                classes = candidate
                evidence = candidate_evidence
            if candidate_evidence:
                break

        building_counts: Counter[str] = Counter()
        south_count = 0
        north_count = 0
        for item in evidence:
            for course in item["schedule"]["courses"]:
                building = _text(course.get("building"))
                if not building:
                    continue
                building_counts[building] += 1
                if "探天楼" in building or "飞天楼" in building:
                    south_count += 1
                if "明志楼" in building:
                    north_count += 1
        if south_count == 0 and north_count == 0:
            campus = "无法确定"
        elif south_count > north_count:
            campus = "南校区"
        elif north_count > south_count:
            campus = "北校区"
        else:
            campus = "混合/不确定"
        return {
            "major": major,
            "grade": classes.get("grade"),
            "campus": campus,
            "building_counts": dict(building_counts),
            "south_count": south_count,
            "north_count": north_count,
            "class_count": len(evidence),
            "truncated": len(classes["classes"]) > self.max_major_classes,
            "evidence": evidence,
        }
