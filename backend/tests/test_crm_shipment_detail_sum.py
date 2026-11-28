"""CRM 出货接口由单值改为明细列表后的取数测试。

2026-11-06 起 ``/hs/getpiliangchuhuo`` 与 ``/hs/getdayangchuhuo`` 的
``data.piliangchuhuo`` 标量改为 ``data.list`` 明细，每行带 ``account`` 金额。
指标配置仍读旧字段时，引擎应回退按 ``data.list[].account`` 求和。
"""

from app.modules.metric.engine import extract_api_scalar

MEASURES = {"kind": "api_scalar_amount", "data_field": "data.piliangchuhuo"}


def test_old_scalar_payload_is_unchanged():
    payload = {"code": 1, "msg": "ok", "data": {"piliangchuhuo": 915173.99}}
    assert extract_api_scalar(payload, MEASURES)["total"] == 915173.99


def test_new_detail_list_is_summed_by_account():
    payload = {
        "code": 1,
        "msg": "ok",
        "data": {
            "list": [
                {"id": 1, "number": "PL-A", "account": "100.10"},
                {"id": 2, "number": "PL-B", "account": "75.40"},
            ]
        },
    }
    result = extract_api_scalar(payload, MEASURES)
    assert result["total"] == 175.5
    assert result["matched_rows"] == 1


def test_empty_detail_list_is_zero():
    payload = {"code": 1, "msg": "ok", "data": {"list": []}}
    assert extract_api_scalar(payload, MEASURES)["total"] == 0.0


def test_detail_list_respects_value_scale():
    payload = {
        "code": 1,
        "msg": "ok",
        "data": {"list": [{"account": "10.5"}, {"account": "4.5"}]},
    }
    measures = {"kind": "api_scalar_amount", "data_field": "data.data", "value_scale": -1}
    assert extract_api_scalar(payload, measures)["total"] == -15.0
