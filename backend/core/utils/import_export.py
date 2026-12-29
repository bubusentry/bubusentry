# -*- coding: utf-8 -*-
import json
import os
import re
from datetime import datetime

import openpyxl
from django.conf import settings
from rest_framework.exceptions import ValidationError

META_REFS_SHEET = "_meta_refs"
_EXPLICIT_ID_RE = re.compile(r"(?:^#(\d+)$|\[#(\d+)\]$)")


def _build_queryset_resolver(queryset, values_name: str):
    """
    Build an unambiguous lookup structure for FK / M2M import columns (R5):
      - Active items indexed by id, display label (list of ids — never silent overwrite),
        optional unique `key`, and optional hierarchical path (`get_region_name`).
      - All items tracked so disabled items produce clear validation errors on explicit edits
        while unchanged exported snapshots can verify record existence.
    """
    model = queryset.model
    has_key = any(getattr(f, "name", None) == "key" for f in model._meta.get_fields())
    has_region_path = callable(getattr(model, "get_region_name", None))

    # R9: Always clone via `.all()` / `.select_related(...)` so class-level QuerySets never freeze `_result_cache`
    active_qs = queryset.all().select_related("parent") if has_region_path else queryset.all()
    all_qs = model.objects.select_related("parent").all() if has_region_path else model.objects.all()

    active_by_id: set[int] = set()
    active_by_label: dict[str, list[int]] = {}
    active_by_key: dict[str, list[int]] = {}
    active_by_path: dict[str, list[int]] = {}

    for obj in active_qs:
        oid = obj.pk
        active_by_id.add(oid)
        lbl = str(getattr(obj, values_name, "") or "").strip()
        if lbl:
            active_by_label.setdefault(lbl, []).append(oid)
        if has_key:
            k = str(getattr(obj, "key", "") or "").strip()
            if k:
                active_by_key.setdefault(k, []).append(oid)
        if has_region_path:
            path_lbl = str(model.get_region_name(obj) or "").strip()
            if path_lbl:
                active_by_path.setdefault(path_lbl, []).append(oid)

    all_by_id: set[int] = set()
    inactive_tokens: set[str] = set()
    for obj in all_qs:
        oid = obj.pk
        all_by_id.add(oid)
        if oid not in active_by_id:
            lbl = str(getattr(obj, values_name, "") or "").strip()
            if lbl:
                inactive_tokens.add(lbl)
            if has_key:
                k = str(getattr(obj, "key", "") or "").strip()
                if k:
                    inactive_tokens.add(k)
            if has_region_path:
                path_lbl = str(model.get_region_name(obj) or "").strip()
                if path_lbl:
                    inactive_tokens.add(path_lbl)

    return {
        "kind": "queryset",
        "active_by_id": active_by_id,
        "active_by_label": active_by_label,
        "active_by_key": active_by_key,
        "active_by_path": active_by_path,
        "all_by_id": all_by_id,
        "inactive_tokens": inactive_tokens,
    }


def _resolve_single_qs_token(resolver: dict, token: str, *, row_num: int, title: str) -> int:
    clean = str(token or "").strip()
    if not clean:
        raise ValidationError(f"第 {row_num} 行「{title}」包含空值")

    m = _EXPLICIT_ID_RE.search(clean)
    if m:
        explicit_id = int(m.group(1) or m.group(2))
        if explicit_id in resolver["active_by_id"]:
            return explicit_id
        if explicit_id in resolver["all_by_id"]:
            raise ValidationError(f"第 {row_num} 行「{title}」引用的「{clean}」已停用，无法分配")
        raise ValidationError(f"第 {row_num} 行「{title}」引用的「{clean}」不存在")

    for bucket, kind_label in (
        (resolver["active_by_path"], "路径"),
        (resolver["active_by_label"], "名称"),
        (resolver["active_by_key"], "标识"),
    ):
        matches = bucket.get(clean)
        if matches:
            if len(matches) == 1:
                return matches[0]
            raise ValidationError(
                f"第 {row_num} 行「{title}」存在多个同名项「{clean}」（{kind_label}不唯一），请使用完整路径或 #ID / key 指定"
            )

    if clean in resolver["inactive_tokens"]:
        raise ValidationError(f"第 {row_num} 行「{title}」包含已停用项「{clean}」，请改选有效项")
    raise ValidationError(f"第 {row_num} 行「{title}」包含无效项「{clean}」")


def _try_exact_m2m_match(resolver: dict, full_text: str, *, row_num: int, title: str):
    """If the entire cell matches an active item (e.g. a role name containing spaces or commas), resolve it unambiguously."""
    clean = full_text.strip()
    if _EXPLICIT_ID_RE.search(clean):
        return [_resolve_single_qs_token(resolver, clean, row_num=row_num, title=title)]
    for bucket, kind_label in (
        (resolver["active_by_path"], "路径"),
        (resolver["active_by_label"], "名称"),
        (resolver["active_by_key"], "标识"),
    ):
        matches = bucket.get(clean)
        if matches:
            if len(matches) == 1:
                return [matches[0]]
            raise ValidationError(
                f"第 {row_num} 行「{title}」存在多个同名项「{clean}」（{kind_label}不唯一），请使用完整路径或 #ID / key 指定"
            )
    return None


def _load_meta_refs(workbook) -> dict[tuple[str, str], tuple[str, object]]:
    """Load optional hidden `_meta_refs` snapshot written by `update_template`."""
    if META_REFS_SHEET not in workbook.sheetnames:
        return {}
    ws = workbook[META_REFS_SHEET]
    refs: dict[tuple[str, str], tuple[str, object]] = {}
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if idx == 0 or not row or len(row) < 4:
            continue
        raw_row_id, field_key, exported_label, exported_ids_json = row[0], row[1], row[2], row[3]
        if raw_row_id in (None, "") or not field_key:
            continue
        row_id_str = str(int(raw_row_id)) if isinstance(raw_row_id, (int, float)) else str(raw_row_id).strip()
        label_str = "" if exported_label is None else str(exported_label).strip()
        try:
            ids_val = json.loads(exported_ids_json) if exported_ids_json not in (None, "") else None
        except Exception:
            continue
        refs[(row_id_str, str(field_key))] = (label_str, ids_val)
    return refs


def import_to_data(file_source, field_data, m2m_fields=None):
    """
    读取导入的excel文件（支持直接上传的文件对象或相对路径）
    R5：严格解析组织/选择字段，禁止同名静默覆盖或未匹配项静默丢弃；
    对 update_template 导出的未编辑单元格按隐藏 `_meta_refs` 稳定标识原样保留（含同名部门与已停用归属）。
    """
    if hasattr(file_source, "read"):
        workbook = openpyxl.load_workbook(file_source)
    else:
        file_path_dir = os.path.join(settings.BASE_DIR, str(file_source))
        workbook = openpyxl.load_workbook(file_path_dir)
    table = workbook[workbook.sheetnames[0]]
    theader = tuple(table.values)[0]  # Excel的表头
    is_update = "更新主键(勿改)" in theader  # 是否导入更新
    if is_update is False:  # 不是更新时,删除id列
        field_data.pop("id", None)

    meta_refs = _load_meta_refs(workbook) if is_update else {}
    m2m_set = set(m2m_fields or [])

    # Build strict choice resolvers
    resolvers: dict[str, dict] = {}
    field_titles: dict[str, str] = {}
    for key, value in field_data.items():
        if isinstance(value, dict):
            field_titles[key] = str(value.get("title") or key)
            choices = value.get("choices", {})
            if choices.get("data"):
                resolvers[key] = {
                    "kind": "data",
                    "map": {str(k).strip(): v for k, v in choices.get("data").items()},
                }
            elif choices.get("queryset") is not None and choices.get("values_name"):
                resolvers[key] = _build_queryset_resolver(choices.get("queryset"), choices.get("values_name"))
        else:
            field_titles[key] = str(value)

    tables = []
    for i, row in enumerate(range(table.max_row)):
        if i == 0:
            continue
        excel_row_num = row + 1
        array = {}
        # Pre-check if entire row is empty (skip trailing empty rows in styled Excel tables)
        raw_cells = [table.cell(row=excel_row_num, column=idx + 2).value for idx in range(len(field_data))]
        if all(c is None or str(c).strip() == "" for c in raw_cells):
            continue

        row_id_str = ""
        for index, (key, values) in enumerate(field_data.items()):
            value_type = values.get("type", "str") if isinstance(values, dict) else "str"
            title = field_titles.get(key, key)
            cell_value = raw_cells[index]

            if key == "id" and cell_value not in (None, ""):
                if isinstance(cell_value, float) and str(cell_value).endswith(".0"):
                    cell_value = int(cell_value)
                elif isinstance(cell_value, str):
                    cell_value = cell_value.strip()
                row_id_str = str(cell_value)
                array[key] = cell_value
                continue

            resolver = resolvers.get(key)
            if resolver and resolver["kind"] == "queryset":
                cell_text = "" if cell_value is None else str(cell_value).strip()
                snap = meta_refs.get((row_id_str, key)) if (is_update and row_id_str) else None
                if snap is not None:
                    exported_label, exported_ids = snap
                    if cell_text == exported_label:
                        # Unchanged cell in update template -> preserve exact original IDs (same-name / disabled safe)
                        if key in m2m_set:
                            ids_list = [int(x) for x in (exported_ids or []) if str(x).isdigit()]
                            missing = [x for x in ids_list if x not in resolver["all_by_id"]]
                            if missing:
                                raise ValidationError(f"第 {excel_row_num} 行「{title}」原绑定记录 #{missing[0]} 已不存在")
                            array[key] = ids_list
                        else:
                            if exported_ids is None:
                                array[key] = None
                            else:
                                eid = int(exported_ids)
                                if eid not in resolver["all_by_id"]:
                                    raise ValidationError(f"第 {excel_row_num} 行「{title}」原绑定记录 #{eid} 已不存在")
                                array[key] = eid
                        continue
                    if cell_text == "" and exported_label != "":
                        # User explicitly cleared a previously populated cell in the update template
                        array[key] = [] if key in m2m_set else None
                        continue

                if cell_text == "":
                    # Empty cell without a non-empty snapshot: omit so partial update preserves existing relation
                    continue

                if key in m2m_set:
                    exact = _try_exact_m2m_match(resolver, cell_text, row_num=excel_row_num, title=title)
                    if exact is not None:
                        array[key] = exact
                    else:
                        tokens = [tok.strip() for tok in re.split(r"[,，;；|]+", cell_text) if tok.strip()]
                        resolved_ids: list[int] = []
                        seen: set[int] = set()
                        for tok in tokens:
                            rid = _resolve_single_qs_token(resolver, tok, row_num=excel_row_num, title=title)
                            if rid not in seen:
                                seen.add(rid)
                                resolved_ids.append(rid)
                        array[key] = resolved_ids
                else:
                    array[key] = _resolve_single_qs_token(resolver, cell_text, row_num=excel_row_num, title=title)
                continue

            if cell_value is None or (isinstance(cell_value, str) and cell_value.strip() == ""):
                continue

            if value_type == "date":
                try:
                    cell_value = datetime.strptime(str(cell_value), "%Y-%m-%d %H:%M:%S").date()
                except Exception:
                    raise ValidationError(f"第 {excel_row_num} 行「{title}」日期格式不正确")
            elif value_type == "datetime":
                try:
                    cell_value = datetime.strptime(str(cell_value), "%Y-%m-%d %H:%M:%S")
                except Exception:
                    raise ValidationError(f"第 {excel_row_num} 行「{title}」日期时间格式不正确")
            else:
                if type(cell_value) is float and str(cell_value).split(".")[1] == "0":
                    cell_value = int(str(cell_value).split(".")[0])
                elif type(cell_value) is str:
                    cell_value = cell_value.strip(" \t\n\r")

            if resolver and resolver["kind"] == "data":
                lookup_key = str(cell_value).strip()
                if lookup_key not in resolver["map"]:
                    raise ValidationError(f"第 {excel_row_num} 行「{title}」包含无效选项「{cell_value}」")
                array[key] = resolver["map"][lookup_key]
            else:
                array[key] = cell_value

        if len(array) != 0:
            tables.append(array)
    return tables
