"""按月全量接口的旧批次清理规则测试。"""

from app.modules.metadata.sync import should_replace_period


def test_crm_shipment_detail_endpoints_replace_period():
    assert should_replace_period("/hs/getpiliangchuhuo") is True
    assert should_replace_period("/hs/getdayangchuhuo") is True


def test_order_analyze_endpoints_still_replace_period():
    assert should_replace_period("/hs/order/orderAnalyze?type=1") is True
    assert should_replace_period("/hs/order/orderAnalyze?type=2") is True
    assert should_replace_period("/hs/order/orderAnalyze?type=3") is True


def test_other_crm_endpoints_keep_batches():
    assert should_replace_period("/hs/getShejifei") is False
    assert should_replace_period("/hs/getReturnOrder") is False
    assert should_replace_period(None) is False
