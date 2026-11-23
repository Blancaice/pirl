"""SWE-bench prediction driver (pure helpers; no network or HF dependency)."""

from eval.swebench import prediction, select_instances


def test_select_instances_respects_limit_and_ids():
    rows = [{"instance_id": f"r{i}"} for i in range(5)]
    assert [r["instance_id"] for r in select_instances(rows, limit=2)] == ["r0", "r1"]
    assert [r["instance_id"] for r in select_instances(rows, instance_ids=["r3"])] == ["r3"]
    assert select_instances(rows, instance_ids=["nope"]) == []
    assert len(select_instances(rows, limit=0)) == 5


def test_prediction_shape_matches_the_harness_contract():
    row = prediction("django__django-11099", "diff --git a/x b/x\n", "pirl")
    assert row == {
        "instance_id": "django__django-11099",
        "model_name_or_path": "pirl",
        "model_patch": "diff --git a/x b/x\n",
    }
