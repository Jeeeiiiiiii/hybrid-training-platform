from gpuplat.stuck import find_stuck

NOW = 1_000_000.0
T = "1970-01-12T13:46:40Z"  # == NOW
EARLY = "1970-01-12T13:44:40Z"  # NOW - 120 s


def workload(job, admitted=True, ns="team-b"):
    return {"metadata": {"name": f"job-{job}-x", "namespace": ns, "ownerReferences": [{"kind": "Job", "name": job}]},
            "status": {"conditions": [{"type": "Admitted", "status": "True" if admitted else "False"}]}}


def pod(job, since=EARLY, reason="Unschedulable", node=None, ns="team-b", deleting=False):
    meta = {"name": f"{job}-abc", "namespace": ns, "creationTimestamp": since,
            "labels": {"batch.kubernetes.io/job-name": job}}
    if deleting:
        meta["deletionTimestamp"] = T
    return {"metadata": meta, "spec": {"nodeName": node} if node else {},
            "status": {"phase": "Pending", "conditions": [
                {"type": "PodScheduled", "status": "False", "reason": reason, "lastTransitionTime": since,
                 "message": "0/4 nodes are available: 1 node(s) were unschedulable, 3 Insufficient nvidia.com/gpu."}]}}


def test_admitted_job_with_unschedulable_pod_is_reported():
    found = find_stuck([workload("b-wait")], [pod("b-wait")], NOW, 60)
    assert [(f["job"], f["unschedulable_seconds"]) for f in found] == [("b-wait", 120)]
    assert "Insufficient nvidia.com/gpu" in found[0]["reason"]


def test_under_the_threshold_is_not_reported():
    assert find_stuck([workload("b-wait")], [pod("b-wait")], NOW, 300) == []


def test_job_not_admitted_is_the_queue_s_business_not_this_check():
    assert find_stuck([workload("b-wait", admitted=False)], [pod("b-wait")], NOW, 60) == []


def test_pod_already_on_a_node_or_being_deleted_is_ignored():
    assert find_stuck([workload("j")], [pod("j", node="gpu-worker")], NOW, 60) == []
    assert find_stuck([workload("j")], [pod("j", deleting=True)], NOW, 60) == []


def test_pending_for_other_reasons_is_ignored():
    assert find_stuck([workload("j")], [pod("j", reason="SchedulingGated")], NOW, 60) == []


def test_same_job_name_in_another_namespace_does_not_match():
    assert find_stuck([workload("j", ns="team-a")], [pod("j", ns="team-b")], NOW, 60) == []
