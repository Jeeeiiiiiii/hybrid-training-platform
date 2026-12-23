import copy

import pytest

from gpuplat.why import QUEUE, explain


def cond(kind, status="True", **more):
    return {"type": kind, "status": status, **more}


JOB = {"metadata": {"name": "train", "labels": {QUEUE: "team-a"}}, "status": {}}
LQ = {"spec": {"clusterQueue": "team-a-cq"}}
CQ = {"spec": {"resourceGroups": [{"flavors": [{"name": "t4", "resources": [
          {"name": "cpu", "nominalQuota": "8"}, {"name": "nvidia.com/gpu", "nominalQuota": "2"}]}]}]},
      "status": {"conditions": [cond("Active")],
                 "flavorsUsage": [{"name": "t4", "resources": [{"name": "nvidia.com/gpu", "total": "2"}]}]}}


def waiting(message):
    return {"spec": {}, "status": {"conditions": [cond("QuotaReserved", "False", message=message)]}}


ADMITTED = {"spec": {}, "status": {"conditions": [cond("QuotaReserved"), cond("Admitted")]}}
NO_NODE = {"metadata": {}, "status": {"phase": "Pending", "conditions": [cond(
    "PodScheduled", "False", reason="Unschedulable", message="0/4 nodes are available: 3 Insufficient nvidia.com/gpu.")]}}
QUOTA = "couldn't assign flavors to pod set main: insufficient unused quota for nvidia.com/gpu in flavor t4, 1 more needed"
TYPE = "couldn't assign flavors to pod set main: flavor t4 doesn't match node affinity"


def why(job=JOB, workload=ADMITTED, pods=(), lq=LQ, cq=CQ):
    return explain(job, workload, list(pods), lq, cq)


def test_quota_and_missing_machine_are_different_answers():
    a, b = why(workload=waiting(QUOTA)), why(pods=[NO_NODE])
    assert (a["state"], a["owner"], a["waiting_helps"]) == ("waiting for quota", "team lead", "yes")
    assert (b["state"], b["owner"], b["waiting_helps"]) == ("no machine can run it", "platform team", "maybe")
    assert a["next_step"] != b["next_step"] and "More quota won't help" in b["next_step"]
    assert a["quota"] == ["cpu in t4: 0 of 8 used", "nvidia.com/gpu in t4: 2 of 2 used"]


@pytest.mark.parametrize("message,state,helps", [
    (TYPE, "wrong GPU type", "no"),
    ("insufficient quota for nvidia.com/gpu in flavor large, previously considered podsets requests (0) + current podset request (5) > "
     "maximum capacity (4), insufficient unused quota for cpu in flavor large, 1 more needed, flavor small doesn't match node affinity",
     "can never fit", "no"),
    ("flavor small doesn't match node affinity, untolerated taint {gpu-lab/gpu-health failed NoSchedule <nil>} in flavor large",
     "GPU pool out of use", "no"),
    ("LocalQueue gpu is stopped", "queue stopped", "no"),
    ("workload namespace doesn't match ClusterQueue selector", "queue stopped", "no"),
    ("Preempted to accommodate a workload (UID: x)", "making room", "yes"),
    (QUOTA + ". Pending the preemption of 1 workload(s)", "making room", "yes"),
    (TYPE + ", insufficient unused quota for nvidia.com/gpu in flavor a100, 1 more needed", "waiting for quota", "yes"),
    ("insufficient quota for nvidia.com/gpu in flavor t4, request > maximum capacity (4 > 2)", "can never fit", "no"),
    ("resource ephemeral-storage unavailable in ClusterQueue", "not covered by the queue", "no"),
    ("something new", "waiting, reason unknown", "maybe"), ("", "waiting, reason unknown", "maybe")])
def test_reasons_kueue_gives(message, state, helps):
    r = why(workload=waiting(message))
    assert (r["state"], r["waiting_helps"]) == (state, helps)
    assert message in r["reason"]


def test_queue_problems():
    unlabelled = copy.deepcopy(JOB)
    del unlabelled["metadata"]["labels"]
    stopped = {**CQ, "status": {"conditions": [cond("Active", "False", message="stopped by an admin")]}}
    r = why(job=unlabelled, workload=None, pods=[NO_NODE])
    assert r["state"] == "no machine can run it" and "outside the team's quota" in r["reason"]
    assert why(job={**unlabelled, "spec": {"suspend": True}}, workload=None)["state"] == "no queue"
    assert why(lq=None)["state"] == "no queue"
    assert why(workload=waiting(""), cq=stopped)["reason"] == "stopped by an admin"
    assert why(workload=None, cq=None)["state"] == "queue stopped"
    assert why(workload=None)["state"] == "not seen yet"
    assert why(workload={"spec": {"active": False}, "status": {}})["state"] == "switched off"


def test_jobs_that_are_not_waiting():
    running = {"metadata": {}, "status": {"phase": "Running"}}
    assert why(pods=[running])["state"] == "running"
    assert why(pods=[running, {"metadata": {}, "status": {"phase": "Pending"}}])["state"] == "starting"
    assert why()["state"] == "starting"
    for ended in ("Failed", "Succeeded"):
        assert why(pods=[{"metadata": {}, "status": {"phase": ended}}, running])["state"] == "running"
    assert why(job={**JOB, "status": {"conditions": [cond("Complete")]}}, workload=None)["state"] == "finished"


def test_states_between_the_queue_and_the_machine():
    conditions = lambda *c, **more: {"spec": {}, "status": {"conditions": list(c), **more}}
    evicted = conditions(cond("Admitted"), cond("Evicted", message="Preempted to accommodate a workload"))
    assert why(workload=evicted)["state"] == "being stopped"
    held = why(workload=conditions(cond("QuotaReserved"), admissionChecks=[{"name": "budget", "state": "Pending"}, {"name": "ok", "state": "Ready"}]))
    assert held["state"] == "waiting for a check" and "budget" in held["reason"] and "ok" not in held["reason"].split(":")[1]
    never = why(workload=conditions(cond("Admitted"), cond("Finished", reason="FailedToStart", message="bad pod template")))
    assert (never["state"], never["reason"], never["waiting_helps"]) == ("will never start", "bad pod template", "no")


def test_problems_only_the_job_owner_can_fix():
    selector = {"metadata": {}, "status": {"phase": "Pending", "conditions": [cond("PodScheduled", "False", reason="Unschedulable",
                message="0/4 nodes are available: 4 node(s) didn't match Pod's node affinity/selector.")]}}
    image = {"metadata": {}, "status": {"phase": "Pending", "containerStatuses": [{"state": {"waiting": {"reason": "ImagePullBackOff"}}}]}}
    for pod, state in ((selector, "no such machine"), (image, "container can't start")):
        r = why(pods=[pod])
        assert (r["state"], r["owner"], r["waiting_helps"]) == (state, "job owner", "no")


def test_a_pod_being_deleted_is_not_the_reason():
    assert why(pods=[{**NO_NODE, "metadata": {"deletionTimestamp": "x"}}])["state"] == "starting"
