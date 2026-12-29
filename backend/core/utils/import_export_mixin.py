# -*- coding: utf-8 -*-
import datetime
import json
from urllib.parse import quote

from django.db import transaction
from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.table import Table, TableStyleInfo
from rest_framework.decorators import action
from rest_framework.request import Request

from core.utils.import_export import META_REFS_SHEET, import_to_data
from core.utils.json_response import DetailResponse, SuccessResponse
from core.utils.request_util import get_verbose_name


class ImportSerializerMixin:
    """
    自定义导入模板、导入功能
    """

    # 导入字段
    import_field_dict = {}
    # 导入序列化器
    import_serializer_class = None
    # 表格表头最大宽度，默认50个字符
    export_column_width = 50

    def is_number(self,num):
        try:
            float(num)
            return True
        except ValueError:
            try:
                import unicodedata
                unicodedata.numeric(num)
                return True
            except (TypeError, ValueError):
                return False

    def get_string_len(self, string):
        """
        获取字符串最大长度
        :param string:
        :return:
        """
        length = 4
        if string is None:
            return length
        if self.is_number(string):
            return length
        for char in string:
            length += 2.1 if ord(char) > 256 else 1
        return round(length, 1) if length <= self.export_column_width else self.export_column_width

    @action(methods=['get','post'],detail=False)
    @transaction.atomic  # Django 事务,防止出错
    def import_data(self, request: Request, *args, **kwargs):
        """
        导入模板
        :param request:
        :param args:
        :param kwargs:
        :return:
        """
        assert self.import_field_dict, "'%s' 请配置对应的导出模板字段。" % self.__class__.__name__
        # 导出模板
        if request.method == "GET":
            # 示例数据
            queryset = self.filter_queryset(self.get_queryset())
            # 导出excel 表
            response = HttpResponse(content_type="application/msexcel")
            response["Access-Control-Expose-Headers"] = f"Content-Disposition"
            response[
                "Content-Disposition"
            ] = f'attachment;filename={quote(str(f"导入{get_verbose_name(queryset)}模板.xlsx"))}'
            wb = Workbook()
            ws1 = wb.create_sheet("data", 1)
            ws1.sheet_state = "hidden"
            ws = wb.active
            row = get_column_letter(len(self.import_field_dict) + 1)
            column = 10
            header_data = [
                "序号",
            ]
            validation_data_dict = {}
            for index, ele in enumerate(self.import_field_dict.values()):
                if isinstance(ele, dict):
                    header_data.append(ele.get("title"))
                    choices = ele.get("choices", {})
                    if choices.get("data"):
                        data_list = []
                        data_list.extend(choices.get("data").keys())
                        validation_data_dict[ele.get("title")] = data_list
                    elif choices.get("queryset") is not None and choices.get("values_name"):
                        data_list = choices.get("queryset").all().values_list(choices.get("values_name"), flat=True)
                        validation_data_dict[ele.get("title")] = list(data_list)
                    else:
                        continue
                    column_letter = get_column_letter(len(validation_data_dict))
                    dv = DataValidation(
                        type="list",
                        formula1=f"{quote_sheetname('data')}!${column_letter}$2:${column_letter}${len(validation_data_dict[ele.get('title')]) + 1}",
                        allow_blank=True,
                    )
                    ws.add_data_validation(dv)
                    dv.add(f"{get_column_letter(index + 2)}2:{get_column_letter(index + 2)}1048576")
                else:
                    header_data.append(ele)
            # 添加数据列
            ws1.append(list(validation_data_dict.keys()))
            for index, validation_data in enumerate(validation_data_dict.values()):
                for inx, ele in enumerate(validation_data):
                    ws1[f"{get_column_letter(index + 1)}{inx + 2}"] = ele
            # 插入导出模板正式数据
            df_len_max = [self.get_string_len(ele) for ele in header_data]
            ws.append(header_data)
            # 　更新列宽
            for index, width in enumerate(df_len_max):
                ws.column_dimensions[get_column_letter(index + 1)].width = width
            tab = Table(displayName="Table1", ref=f"A1:{row}{column}")  # 名称管理器
            style = TableStyleInfo(
                name="TableStyleLight11",
                showFirstColumn=True,
                showLastColumn=True,
                showRowStripes=True,
                showColumnStripes=True,
            )
            tab.tableStyleInfo = style
            ws.add_table(tab)
            wb.save(response)
            return response
        else:
            # 从excel中组织对应的数据结构，然后使用序列化器保存
            queryset = self.filter_queryset(self.get_queryset())
            # 获取多对多字段
            m2m_fields = [
                ele.name
                for ele in queryset.model._meta.get_fields()
                if hasattr(ele, "many_to_many") and ele.many_to_many == True
            ]
            import_field_dict = {'id': '更新主键(勿改)', **self.import_field_dict}
            uploaded_file = request.FILES.get("file") if hasattr(request, "FILES") else None
            file_source = uploaded_file or request.data.get("url")
            if not file_source:
                from core.utils.json_response import ErrorResponse
                return ErrorResponse(msg="请上传有效的 Excel 文件", code=400, status=400)
            data = import_to_data(file_source, import_field_dict, m2m_fields)
            validated_items = []
            for ele in data:
                raw_id = ele.get('id')
                instance = queryset.filter(id=raw_id).first() if raw_id not in (None, '') else None
                serializer = self.import_serializer_class(
                    instance,
                    data=ele,
                    partial=(instance is not None),
                    request=request,
                )
                serializer.is_valid(raise_exception=True)
                validated_items.append((instance, serializer))
            batch_validator = getattr(self, "validate_import_batch", None)
            if callable(batch_validator):
                batch_validator(validated_items, request=request)
            for _instance, serializer in validated_items:
                serializer.save()
            return DetailResponse(msg=f"导入成功！")

    @action(methods=['get'],detail=False)
    def update_template(self,request):
        queryset = self.filter_queryset(self.get_queryset())
        assert self.import_field_dict, "'%s' 请配置对应的导入模板字段。" % self.__class__.__name__
        assert self.import_serializer_class, "'%s' 请配置对应的导入序列化器。" % self.__class__.__name__
        data = self.import_serializer_class(queryset, many=True, request=request).data
        # 导出excel 表
        response = HttpResponse(content_type="application/msexcel")
        response["Access-Control-Expose-Headers"] = f"Content-Disposition"
        response["content-disposition"] = f'attachment;filename={quote(str(f"导出{get_verbose_name(queryset)}.xlsx"))}'
        wb = Workbook()
        ws1 = wb.create_sheet("data", 1)
        ws1.sheet_state = "hidden"
        ws_meta = wb.create_sheet(META_REFS_SHEET, 2)
        ws_meta.sheet_state = "hidden"
        ws_meta.append(["row_id", "field_key", "exported_label", "exported_ids_json"])
        ws = wb.active
        header_data = ["序号", "更新主键(勿改)"]
        # Each spec: (field_key, display_key_or_none, reverse_choice_lookup_or_none, is_queryset_ref)
        column_specs = [("id", None, None, False)]
        #----设置选项----
        validation_data_dict = {}
        for index, (key, value) in enumerate(self.import_field_dict.items()):
            if isinstance(value, dict):
                header_data.append(value.get("title"))
                choices = value.get("choices", {})
                reverse_map = None
                is_qs_ref = False
                if choices.get("data"):
                    data_list = list(choices.get("data").keys())
                    validation_data_dict[value.get("title")] = data_list
                    # Key by (type, val) so bool True/False never collide with int 1/0
                    reverse_map = {(type(v), v): k for k, v in choices.get("data").items()}
                elif choices.get("queryset") is not None and choices.get("values_name"):
                    is_qs_ref = True
                    val_name = choices.get("values_name")
                    qs_choices = choices.get("queryset").all()
                    data_list = list(qs_choices.values_list(val_name, flat=True))
                    validation_data_dict[value.get("title")] = data_list
                    # Look up display labels across all records (including inactive) so existing rows stay readable
                    reverse_map = {
                        row["id"]: row[val_name]
                        for row in qs_choices.model.objects.values("id", val_name)
                    }
                column_specs.append((key, value.get("display"), reverse_map, is_qs_ref))
                if value.get("title") in validation_data_dict and validation_data_dict[value.get("title")]:
                    column_letter = get_column_letter(len(validation_data_dict))
                    dv = DataValidation(
                        type="list",
                        formula1=f"{quote_sheetname('data')}!${column_letter}$2:${column_letter}${len(validation_data_dict[value.get('title')]) + 1}",
                        allow_blank=True,
                    )
                    ws.add_data_validation(dv)
                    dv.add(f"{get_column_letter(index + 3)}2:{get_column_letter(index + 3)}1048576")
            else:
                header_data.append(value)
                column_specs.append((key, None, None, False))
        # 添加数据列
        ws1.append(list(validation_data_dict.keys()))
        for index, validation_data in enumerate(validation_data_dict.values()):
            for inx, ele in enumerate(validation_data):
                ws1[f"{get_column_letter(index + 1)}{inx + 2}"] = ele
        #--------
        df_len_max = [self.get_string_len(ele) for ele in header_data]
        last_col = get_column_letter(len(header_data))
        column = 1
        ws.append(header_data)
        for index, results in enumerate(data):
            results_list = []
            row_pk = results.get("id")
            for spec_idx, (field_key, display_key, reverse_map, is_qs_ref) in enumerate(column_specs):
                raw_val = results.get(field_key)
                if display_key and display_key in results:
                    val = results.get(display_key)
                else:
                    if reverse_map is not None:
                        if raw_val is None or raw_val == "":
                            val = ""
                        elif isinstance(raw_val, list):
                            labels = []
                            for item_v in raw_val:
                                lbl = reverse_map.get((type(item_v), item_v), reverse_map.get(item_v))
                                if lbl is not None and lbl != "":
                                    labels.append(str(lbl))
                            val = ",".join(labels)
                        else:
                            val = reverse_map.get((type(raw_val), raw_val), reverse_map.get(raw_val, raw_val))
                    else:
                        val = raw_val
                if val is None or val == "":
                    cell_out = ""
                elif isinstance(val, list):
                    cell_out = ",".join(str(x) for x in val if x is not None)
                else:
                    cell_out = val
                results_list.append(cell_out)
                if is_qs_ref and row_pk not in (None, ""):
                    ws_meta.append([
                        row_pk,
                        field_key,
                        "" if cell_out is None else str(cell_out).strip(),
                        json.dumps(raw_val, ensure_ascii=False),
                    ])
                if isinstance(cell_out, str):
                    col_idx = spec_idx + 1  # offset for leading "序号" column
                    result_column_width = self.get_string_len(cell_out)
                    if col_idx < len(df_len_max) and result_column_width > df_len_max[col_idx]:
                        df_len_max[col_idx] = result_column_width
            ws.append([index + 1, *results_list])
            column += 1
        # 更新列宽
        for index, width in enumerate(df_len_max):
            ws.column_dimensions[get_column_letter(index + 1)].width = width
        tab = Table(displayName="Table", ref=f"A1:{last_col}{max(column, 2)}")  # 名称管理器
        style = TableStyleInfo(
            name="TableStyleLight11",
            showFirstColumn=True,
            showLastColumn=True,
            showRowStripes=True,
            showColumnStripes=True,
        )
        tab.tableStyleInfo = style
        ws.add_table(tab)
        wb.save(response)
        return response


class ExportSerializerMixin:
    """
    自定义导出功能
    """

    # 导出字段
    export_field_label = []
    # 导出序列化器
    export_serializer_class = None
    # 表格表头最大宽度，默认50个字符
    export_column_width = 50

    def is_number(self,num):
        try:
            float(num)
            return True
        except ValueError:
            try:
                import unicodedata
                unicodedata.numeric(num)
                return True
            except (TypeError, ValueError):
                return False

    def get_string_len(self, string):
        """
        获取字符串最大长度
        :param string:
        :return:
        """
        length = 4
        if string is None:
            return length
        if self.is_number(string):
            return length
        for char in string:
            length += 2.1 if ord(char) > 256 else 1
        return round(length, 1) if length <= self.export_column_width else self.export_column_width

    @action(methods=['get'],detail=False)
    def export_data(self, request: Request, *args, **kwargs):
        """
        导出功能
        :param request:
        :param args:
        :param kwargs:
        :return:
        """
        queryset = self.filter_queryset(self.get_queryset())
        assert self.export_field_label, "'%s' 请配置对应的导出模板字段。" % self.__class__.__name__
        assert self.export_serializer_class, "'%s' 请配置对应的导出序列化器。" % self.__class__.__name__
        data = self.export_serializer_class(queryset, many=True, request=request).data
        # 直接导出 excel 表
        response = HttpResponse(content_type="application/msexcel")
        response["Access-Control-Expose-Headers"] = f"Content-Disposition"
        response["content-disposition"] = f'attachment;filename={quote(str(f"导出{get_verbose_name(queryset)}.xlsx"))}'
        wb = Workbook()
        ws = wb.active
        header_data = ["序号", *self.export_field_label.values()]
        hidden_header = ["#", *self.export_field_label.keys()]
        df_len_max = [self.get_string_len(ele) for ele in header_data]
        row = get_column_letter(len(self.export_field_label) + 1)
        column = 1
        ws.append(header_data)
        for index, results in enumerate(data):
            results_list = []
            for h_index, h_item in enumerate(hidden_header):
                for key,val in results.items():
                    if key == h_item:
                        if val is None or val=="":
                            results_list.append("")
                        else:
                            results_list.append(val)
                        # 计算最大列宽度
                        result_column_width = self.get_string_len(val)
                        if h_index !=0 and result_column_width > df_len_max[h_index]:
                            df_len_max[h_index] = result_column_width
            ws.append([index + 1, *results_list])
            column += 1
        # 　更新列宽
        for index, width in enumerate(df_len_max):
            ws.column_dimensions[get_column_letter(index + 1)].width = width
        tab = Table(displayName="Table", ref=f"A1:{row}{column}")  # 名称管理器
        style = TableStyleInfo(
            name="TableStyleLight11",
            showFirstColumn=True,
            showLastColumn=True,
            showRowStripes=True,
            showColumnStripes=True,
        )
        tab.tableStyleInfo = style
        ws.add_table(tab)
        wb.save(response)
        return response
