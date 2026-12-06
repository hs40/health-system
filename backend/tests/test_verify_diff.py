"""校验口径（2026-10-21 决策 Q7）：递归叶子比对 + 双向覆盖。

真实故障背景：校验把嵌套结构（``splitSummaries``）**整体**比较，
Garmin 后来给接口加了 ``numClimbsAttempted`` / ``numClimbsCompleted`` 两个字段，
本地冻结的 raw 没有 → 156 条活动永久报「字段不符」，真缺口（体重 0 条、
活动少 1 条）被噪声淹没。

新口径：
- **只有同一路径的叶子值不同才算错误**；
- 云端新增字段 = schema 漂移（信息，不报错）；
- 覆盖必须**双向**：Garmin 有而 Tredict 无（上传遗漏）也要报。
"""

from __future__ import annotations

from app.domain.verify import deep_diff


def test_new_cloud_field_is_drift_not_mismatch() -> None:
    """云端多出的字段 → 不算错误（drift）。"""
    local = {"splitSummaries": [{"duration": 585.424, "splitType": "INTERVAL_ACTIVE"}]}
    remote = {
        "splitSummaries": [
            {
                "duration": 585.424,
                "splitType": "INTERVAL_ACTIVE",
                "numClimbsAttempted": 0,
                "numClimbsCompleted": 0,
            }
        ]
    }
    mismatches, cloud_only, local_only = deep_diff(local, remote)
    assert mismatches == {}
    assert "splitSummaries[0].numClimbsAttempted" in cloud_only
    assert local_only == []


def test_leaf_value_difference_is_mismatch() -> None:
    """同一路径值不同 → 必须报错，并定位到叶子。"""
    local = {"splitSummaries": [{"duration": 585.424, "splitType": "INTERVAL_ACTIVE"}]}
    remote = {"splitSummaries": [{"duration": 600.0, "splitType": "INTERVAL_ACTIVE"}]}
    mismatches, cloud_only, _ = deep_diff(local, remote)
    assert "splitSummaries[0].duration" in mismatches
    assert mismatches["splitSummaries[0].duration"]["local"] == 585.424
    assert mismatches["splitSummaries[0].duration"]["remote"] == 600.0
    assert cloud_only == []


def test_local_only_field_is_reported_separately() -> None:
    """本地有、云端没有 → 单独归类（可能是云端下线字段，不算数据错）。"""
    mismatches, cloud_only, local_only = deep_diff({"legacyField": 1, "x": 2}, {"x": 2})
    assert mismatches == {} and cloud_only == []
    assert local_only == ["legacyField"]


def test_list_length_difference_is_mismatch() -> None:
    """列表长度不同 → 报错（不是 schema 漂移）。"""
    mismatches, _, _ = deep_diff({"laps": [1, 2, 3]}, {"laps": [1, 2]})
    assert "laps" in mismatches


def test_numeric_tolerance_respected() -> None:
    """浮点**表示**噪声在容差内不算错（项目口径 1e-9，刻意严格）。"""
    mismatches, _, _ = deep_diff({"v": 585.424}, {"v": 585.4240000000001})
    assert mismatches == {}
