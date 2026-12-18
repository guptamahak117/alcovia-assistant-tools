import json
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def call(tool, caller, role, args=None):
    return client.post(f"/tools/{tool}", json={"caller_id":caller,"role":role,"args":args or {}}).json()

def setup_function():
    client.post("/reset")

def test_all_sample_calls():
    samples=json.loads((Path(__file__).parents[1]/"data"/"sample_calls.json").read_text())
    for sample in samples:
        req=sample["request"]
        got=client.post(f"/tools/{sample['tool']}",json=req).json()
        assert got["ok"] is True, (sample["tool"],got)
        # Sample response fields must be present; some generated IDs are intentionally variable.
        expected=sample["response"]["data"]
        if sample["tool"] == "escalate_to_coach":
            assert got["data"]["task"]["student_id"] == expected["task"]["student_id"]
            assert got["data"]["task"]["coach_id"] == expected["task"]["coach_id"]
        elif sample["tool"] == "log_feedback":
            assert got["data"]["feedback"]["student_id"] == expected["feedback"]["student_id"]
        elif sample["tool"] == "reschedule_session":
            assert got["data"]["session"]["start"] == expected["session"]["start"]
        elif sample["tool"] == "search_faqs":
            assert got["data"]["results"][0]["faq_id"] == expected["results"][0]["faq_id"]
        else:
            assert got["data"] == expected

def test_parent_can_see_both_children_but_not_other_family():
    got=call("list_students","P004","parent")
    assert {x["student_id"] for x in got["data"]["students"]} == {"ST005","ST006"}
    denied=call("get_roadmap","P004","parent",{"student_id":"ST007"})
    assert denied["error"]["code"]=="forbidden"

def test_two_parents_can_access_same_student():
    assert call("get_progress","P006","parent",{"student_id":"ST008"})["ok"]
    assert call("get_progress","P007","parent",{"student_id":"ST008"})["ok"]

def test_coach_cannot_read_unassigned_student():
    got=call("list_sessions","C01","coach",{"student_id":"ST003"})
    assert got["error"]["code"]=="forbidden"

def test_teen_cannot_impersonate_another_student():
    got=call("get_roadmap","ST001","teen",{"student_id":"ST002"})
    assert got["error"]["code"]=="forbidden"

def test_missing_roadmap_is_not_fabricated():
    got=call("get_roadmap","ST015","teen",{"student_id":"ST015"})
    assert got["error"]["code"]=="not_found"

def test_no_internal_notes_or_logger_identity_leak():
    sessions=call("list_sessions","ST001","teen",{"student_id":"ST001"})["data"]["sessions"]
    assert sessions and all("internal_note" not in x for x in sessions)
    progress=call("get_progress","ST001","teen",{"student_id":"ST001"})["data"]["entries"]
    assert all("logged_by" not in x for x in progress)

def test_internal_faq_hidden_from_parent_but_visible_to_coach():
    q={"query":"retention discount coach offer"}
    parent=call("search_faqs","P001","parent",q)
    coach=call("search_faqs","C01","coach",q)
    assert all(x["faq_id"]!="F020" for x in parent["data"]["results"])
    assert any(x["faq_id"]=="F020" for x in coach["data"]["results"])

def test_faq_duplicate_prefers_newer_reschedule_policy():
    got=call("search_faqs","ST001","teen",{"query":"how do I reschedule a session"})
    matches=[x for x in got["data"]["results"] if x["question"].lower()=="how do i reschedule a session?"]
    assert len(matches)==1 and matches[0]["faq_id"]=="F017"

def test_reschedule_persists_and_is_logged():
    got=call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00+05:30"})
    assert got["ok"] and got["data"]["session"]["start"]=="2026-12-28T17:30:00+05:30"
    sessions=call("list_sessions","P014","parent",{"student_id":"ST014","status":"upcoming"})
    assert next(x for x in sessions["data"]["sessions"] if x["session_id"]=="S005")["start"]=="2026-12-28T17:30:00+05:30"
    log=Path(__file__).parents[1]/"actions_log.jsonl"
    assert "reschedule_session" in log.read_text()

def test_reschedule_rejects_unauthorized_and_invalid_time():
    assert call("reschedule_session","P001","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00+05:30"})["error"]["code"]=="forbidden"
    assert call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-20T17:30:00+05:30"})["error"]["code"]=="invalid_request"
    assert call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00"})["error"]["code"]=="invalid_request"

def test_feedback_requires_student_access_and_nonempty_text():
    assert call("log_feedback","ST001","teen",{"student_id":"ST002","text":"hello"})["error"]["code"]=="forbidden"
    assert call("log_feedback","ST001","teen",{"student_id":"ST001","text":" "})["error"]["code"]=="invalid_request"

def test_progress_range_is_inclusive_and_validated():
    got=call("get_progress","P012","parent",{"student_id":"ST012","from":"2026-12-05","to":"2026-12-10"})
    assert [x["date"] for x in got["data"]["entries"]]==["2026-12-05","2026-12-10"]
    bad=call("get_progress","P012","parent",{"student_id":"ST012","from":"2026-12-11","to":"2026-12-01"})
    assert bad["error"]["code"]=="invalid_request"

def test_reset_restores_session_and_clears_actions():
    client.post("/reset")
    assert not (Path(__file__).parents[1]/"actions_log.jsonl").read_text()
    got=call("list_sessions","P014","parent",{"student_id":"ST014","status":"upcoming"})
    assert next(x for x in got["data"]["sessions"] if x["session_id"]=="S005")["start"]=="2026-12-29T16:30:00+05:30"

def test_tools_endpoint_has_eight_tools():
    got=client.get("/tools").json()
    assert len(got)==8
    assert {x["name"] for x in got} == {"list_students","get_roadmap","list_sessions","get_progress","search_faqs","reschedule_session","escalate_to_coach","log_feedback"}


def test_parent_and_coach_student_lists_are_scoped():
    assert {x["student_id"] for x in call("list_students","C01","coach")["data"]["students"]} == {"ST001","ST002","ST005","ST008","ST012"}
    assert {x["student_id"] for x in call("list_students","P006","parent")["data"]["students"]} == {"ST008"}

def test_name_filter_is_case_and_whitespace_insensitive():
    got=call("list_students","C02","coach",{"name":"  KHANNA   "})
    assert [x["student_id"] for x in got["data"]["students"]] == ["ST011"]

def test_unknown_and_malformed_id_errors():
    assert call("get_roadmap","ST999","teen",{"student_id":"ST999"})["error"]["code"]=="forbidden"
    assert call("get_roadmap","ST001","teen",{})["error"]["code"]=="invalid_request"
    assert call("get_roadmap","ST001","teen",{"student_id":"ST999"})["error"]["code"]=="not_found"
    assert call("get_roadmap","P001","parent",{"student_id":"ST001","extra":"x"})["error"]["code"]=="invalid_request"

def test_session_status_filters_and_sorting():
    upcoming=call("list_sessions","ST001","teen",{"student_id":"ST001","status":"upcoming"})["data"]["sessions"]
    past=call("list_sessions","ST001","teen",{"student_id":"ST001","status":"past"})["data"]["sessions"]
    assert all(x["status"]=="scheduled" for x in upcoming)
    assert all(x["status"]=="completed" or x["start"] < "2026-12-21T10:00:00+05:30" for x in past)
    assert [x["start"] for x in upcoming] == sorted(x["start"] for x in upcoming)
    assert call("list_sessions","ST001","teen",{"student_id":"ST001","status":"future"})["error"]["code"]=="invalid_request"

def test_cancelled_sessions_are_not_returned():
    all_sessions=call("list_sessions","ST004","teen",{"student_id":"ST004"})["data"]["sessions"]
    assert all(x["status"]!="cancelled" for x in all_sessions)

def test_faq_search_returns_no_guess_for_unmatched_question():
    got=call("search_faqs","ST001","teen",{"query":"quantum teleportation"})
    assert got["data"]["results"]==[]

def test_faq_internal_entry_not_disclosed_to_student():
    got=call("search_faqs","ST001","teen",{"query":"escalation SLA acknowledged"})
    assert all(x["faq_id"]!="F021" for x in got["data"]["results"])

def test_action_records_are_distinct_and_auditable():
    first=call("escalate_to_coach","P009","parent",{"student_id":"ST009","reason":"support","summary":"Please follow up."})
    second=call("log_feedback","ST010","teen",{"student_id":"ST010","text":"Workshop was difficult."})
    assert first["data"]["task"]["task_id"]=="T-0001"
    assert second["data"]["feedback"]["feedback_id"]=="FB-0001"
    lines=(Path(__file__).parents[1]/"actions_log.jsonl").read_text().splitlines()
    assert len(lines)==2
    assert json.loads(lines[0])["type"]=="escalate_to_coach"
    assert json.loads(lines[1])["type"]=="log_feedback"

def test_reschedule_rejects_cancelled_or_completed_session():
    completed=call("reschedule_session","P014","parent",{"session_id":"S064","new_datetime":"2026-12-28T17:30:00+05:30"})
    assert completed["error"]["code"]=="invalid_request"

def test_reschedule_rejects_winter_break():
    got=call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-31T17:30:00+05:30"})
    assert got["error"]["code"]=="invalid_request"

def test_reschedule_rejects_unknown_session_and_conflicting_overlap():
    missing=call("reschedule_session","P014","parent",{"session_id":"S999","new_datetime":"2026-12-28T17:30:00+05:30"})
    assert missing["error"]["code"]=="not_found"
    conflict=call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-26T18:00:00+05:30"})
    assert conflict["error"]["code"]=="invalid_request"

def test_escalation_and_feedback_reject_unlinked_students():
    assert call("escalate_to_coach","P001","parent",{"student_id":"ST002","reason":"other","summary":"Help"})["error"]["code"]=="forbidden"
    assert call("log_feedback","ST001","teen",{"student_id":"ST002","text":"Help"})["error"]["code"]=="forbidden"

def test_blank_faq_and_unknown_tool_errors():
    assert call("search_faqs","ST001","teen",{"query":"  "})["error"]["code"]=="invalid_request"
    got=client.post("/tools/unknown_tool",json={"caller_id":"ST001","role":"teen","args":{}}).json()
    assert got["error"]["code"]=="not_found"
