from __future__ import annotations
import json, re, threading
from pathlib import Path
from datetime import datetime, date, timedelta
from typing import Any
from fastapi import FastAPI, Body
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
LOG_PATH = ROOT / "actions_log.jsonl"
LOCK = threading.RLock()

FILES = ["students", "parents", "coaches", "roadmaps", "sessions",
         "progress_logs", "faqs", "meta"]
def load_json(name: str):
    with (DATA_DIR / f"{name}.json").open(encoding="utf-8") as f:
        return json.load(f)

def save_json(name: str, value):
    tmp = DATA_DIR / f".{name}.tmp"
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(DATA_DIR / f"{name}.json")

def load_state():
    return {name: load_json(name) for name in FILES}

ORIGINAL = load_state()
STATE = load_state()
NOW = datetime.fromisoformat(STATE["meta"]["now"])

app = FastAPI(title="Alcovia Assistant Tools", version="1.0.0")

class ToolError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message

def fail(code, message):
    raise ToolError(code, message)

def response_error(exc: ToolError):
    return JSONResponse(status_code=200, content={"ok": False, "error":
        {"code": exc.code, "message": exc.message}})

def identity(caller_id: Any, role: Any):
    if role not in ("teen", "parent", "coach") or not isinstance(caller_id, str) or not caller_id.strip():
        fail("invalid_request", "Provide a valid caller_id and role (teen, parent or coach).")
    key = {"teen": "student_id", "parent": "parent_id", "coach": "coach_id"}[role]
    if not any(x.get(key) == caller_id for x in STATE[{"teen":"students","parent":"parents","coach":"coaches"}[role]]):
        fail("forbidden", "The supplied caller identity is not recognized for this role.")
    return caller_id, role

def student_record(student_id):
    if not isinstance(student_id, str) or not student_id.strip():
        fail("invalid_request", "student_id is required.")
    s = next((x for x in STATE["students"] if x["student_id"] == student_id), None)
    if not s:
        fail("not_found", "No student exists with that student_id.")
    return s

def can_access(caller_id, role, student_id):
    s = student_record(student_id)
    allowed = (
        (role == "teen" and caller_id == student_id) or
        (role == "parent" and caller_id in s.get("parent_ids", [])) or
        (role == "coach" and caller_id == s.get("coach_id"))
    )
    if not allowed:
        fail("forbidden", "You are not allowed to access this student's information.")
    return s

def require_args(args, required):
    if not isinstance(args, dict):
        fail("invalid_request", "args must be a JSON object.")
    missing = [k for k in required if k not in args or args[k] is None or args[k] == ""]
    if missing:
        fail("invalid_request", "Missing required argument(s): " + ", ".join(missing) + ".")

def parse_date(value, field):
    if not isinstance(value, str):
        fail("invalid_request", f"{field} must be an ISO date (YYYY-MM-DD).")
    try: return date.fromisoformat(value)
    except ValueError: fail("invalid_request", f"{field} must be an ISO date (YYYY-MM-DD).")

def parse_datetime(value, field="new_datetime"):
    if not isinstance(value, str):
        fail("invalid_request", f"{field} must be an ISO 8601 datetime with timezone.")
    try: dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError: fail("invalid_request", f"{field} must be a valid ISO 8601 datetime.")
    if dt.tzinfo is None:
        fail("invalid_request", f"{field} must include a timezone offset.")
    return dt

def log_action(action):
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(action, ensure_ascii=False) + "\n")

def unique_records(items, key):
    seen, out = set(), []
    for item in items:
        value = item.get(key)
        if value not in seen:
            seen.add(value); out.append(item)
    return out

def normalize(s):
    return re.sub(r"\s+", " ", str(s or "").strip().casefold())

def tool_list():
    return [
      {"name":"list_students","description":"List only the students the authenticated caller is permitted to act for. Teens see only themselves; parents see their linked children; coaches see their assigned students. Optionally filter by a student's name. Does not expose phone numbers or parent details.","parameters":{"type":"object","properties":{"name":{"type":"string","description":"Optional partial student name; matching ignores case and extra whitespace."}},"additionalProperties":False}},
      {"name":"get_roadmap","description":"Retrieve a student's goals and milestones, including statuses and due dates. Requires an explicit student_id and an existing relationship between the caller and that student. A missing roadmap is reported as not_found.","parameters":{"type":"object","properties":{"student_id":{"type":"string"}},"required":["student_id"],"additionalProperties":False}},
      {"name":"list_sessions","description":"List a student's family-visible sessions, sorted by start time. Use status='upcoming' for scheduled sessions at or after the program's current time, or 'past' for sessions before now / completed sessions. Cancelled sessions are excluded. Internal mentor notes are never returned.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"status":{"type":"string","enum":["upcoming","past"]}},"required":["student_id"],"additionalProperties":False}},
      {"name":"get_progress","description":"Retrieve dated progress entries for a student, optionally bounded by inclusive ISO dates. Only the entry text and date are returned; internal logging identity is not exposed. Requires permission for that student.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"from":{"type":"string","format":"date"},"to":{"type":"string","format":"date"}},"required":["student_id"],"additionalProperties":False}},
      {"name":"search_faqs","description":"Search programme FAQs by meaning-related words. Public FAQs are available to all authenticated roles; internal-only FAQs are visible only to coaches. Returns matching answers with their update dates; an empty result means the data contains no supported answer.","parameters":{"type":"object","properties":{"query":{"type":"string","minLength":1}},"required":["query"],"additionalProperties":False}},
      {"name":"reschedule_session","description":"Move an existing scheduled session belonging to a student linked to the caller. Requires a timezone-aware future datetime. Enforces the latest published rescheduling notice and monthly limit, avoids overlapping sessions for the same student, and rejects the programme winter break. Does not send notifications.","parameters":{"type":"object","properties":{"session_id":{"type":"string"},"new_datetime":{"type":"string","format":"date-time"}},"required":["session_id","new_datetime"],"additionalProperties":False}},
      {"name":"escalate_to_coach","description":"Create an auditable task for the student's assigned coach. Caller must be the student, a linked parent, or assigned coach. Requires a concise reason and summary; this tool creates a task record only and sends no message.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"reason":{"type":"string","minLength":1},"summary":{"type":"string","minLength":1}},"required":["student_id","reason","summary"],"additionalProperties":False}},
      {"name":"log_feedback","description":"Record feedback or a complaint against a student account. Only that teen, a linked parent, or the assigned coach may submit it. The text is stored in the action log and is not sent to anyone.","parameters":{"type":"object","properties":{"student_id":{"type":"string"},"text":{"type":"string","minLength":1}},"required":["student_id","text"],"additionalProperties":False}}
    ]

def run_tool(name, caller_id, role, args):
    caller_id, role = identity(caller_id, role)
    if not isinstance(args, dict): fail("invalid_request", "args must be a JSON object.")
    allowed_args = {
        "list_students":{"name"}, "get_roadmap":{"student_id"},
        "list_sessions":{"student_id","status"}, "get_progress":{"student_id","from","to"},
        "search_faqs":{"query"}, "reschedule_session":{"session_id","new_datetime"},
        "escalate_to_coach":{"student_id","reason","summary"}, "log_feedback":{"student_id","text"}
    }
    if name not in allowed_args: fail("not_found", f"Unknown tool: {name}")
    unexpected = set(args) - allowed_args[name]
    if unexpected: fail("invalid_request", "Unexpected argument(s): " + ", ".join(sorted(unexpected)) + ".")
    if name == "list_students":
        allowed = []
        if role == "teen": allowed = [next(x for x in STATE["students"] if x["student_id"] == caller_id)]
        elif role == "parent":
            ids = next(x for x in STATE["parents"] if x["parent_id"] == caller_id)["student_ids"]
            allowed = [x for x in STATE["students"] if x["student_id"] in ids]
        else:
            ids = next(x for x in STATE["coaches"] if x["coach_id"] == caller_id)["student_ids"]
            allowed = [x for x in STATE["students"] if x["student_id"] in ids]
        if args.get("name") is not None and not isinstance(args.get("name"), str):
            fail("invalid_request", "name must be a string.")
        name_filter = normalize(args.get("name", ""))
        if name_filter: allowed = [s for s in allowed if name_filter in normalize(s["name"])]
        return {"students":[{k:s[k] for k in ("student_id","name","grade","coach_id","status")} for s in allowed]}

    if name == "search_faqs":
        if not isinstance(args.get("query"), str):
            fail("invalid_request", "query must be a string.")
        q = normalize(args.get("query"))
        if not q: fail("invalid_request", "query is required and must not be blank.")
        stopwords = {"how","what","is","a","an","the","i","do","does","can","my","me","we","to","of","for","in","on","are","and","or","please","tell"}
        def terms(value):
            out=set()
            for word in re.findall(r"[a-z0-9]+", normalize(value)):
                if word in stopwords: continue
                if word.endswith("ed") and len(word)>4: word=word[:-1]
                elif word.endswith("s") and len(word)>3: word=word[:-1]
                out.add(word)
            return out
        tokens = terms(q)
        if not tokens: fail("invalid_request", "query must contain a meaningful search term.")
        faqs = [f for f in STATE["faqs"] if f.get("audience") != "internal" or role == "coach"]
        scored = []
        for f in faqs:
            text = f["question"] + " " + f["answer"] + " " + f.get("category","")
            ft = terms(text)
            score = len(tokens & ft) / max(1, len(tokens))
            if score >= 0.5:
                scored.append((score, f))
        scored.sort(key=lambda item: (-item[0], item[1].get("updated_at","")), reverse=False)
        results = [{"faq_id":f["faq_id"],"question":f["question"],"answer":f["answer"],"updated_at":f["updated_at"]} for _,f in scored[:8]]
        # Resolve duplicate questions by preferring the newest entry, then rank relevant alternatives.
        by_question = {}
        for item in results:
            key = normalize(item["question"])
            if key not in by_question or item["updated_at"] > by_question[key]["updated_at"]:
                by_question[key] = item
        results = sorted(by_question.values(), key=lambda x: (-len(tokens & set(re.findall(r"[a-z0-9]+", normalize(x["question"]+" "+x["answer"])))), x["faq_id"]))
        return {"results":results}

    if name in ("get_roadmap","list_sessions","get_progress","escalate_to_coach","log_feedback"):
        require_args(args, ["student_id"])
        sid = args["student_id"]
        can_access(caller_id, role, sid)
        if name == "get_roadmap":
            roadmap = next((r for r in STATE["roadmaps"] if r["student_id"] == sid), None)
            if not roadmap: fail("not_found", "No roadmap is available for this student.")
            return roadmap
        if name == "list_sessions":
            status = args.get("status")
            if status not in (None, "upcoming", "past"):
                fail("invalid_request", "status must be 'upcoming', 'past', or omitted.")
            rows = unique_records([s for s in STATE["sessions"] if s["student_id"] == sid], "session_id")
            selected=[]
            for s in rows:
                if s.get("status") == "cancelled": continue
                start = datetime.fromisoformat(s["start"])
                if status == "upcoming" and not (s.get("status") == "scheduled" and start >= NOW): continue
                if status == "past" and not (s.get("status") == "completed" or start < NOW): continue
                selected.append(s)
            selected.sort(key=lambda s:s["start"])
            return {"sessions":[{"session_id":s["session_id"],"student_id":s["student_id"],"type":s["type"],
                "mentor_name":s["mentor_name"],"start":s["start"],"duration_min":s["duration_min"],
                "status":s["status"],"summary":s.get("summary_for_family") or None} for s in selected]}
        if name == "get_progress":
            start = parse_date(args["from"], "from") if args.get("from") else None
            end = parse_date(args["to"], "to") if args.get("to") else None
            if start and end and start > end: fail("invalid_request", "'from' must be on or before 'to'.")
            rows=[]
            for entry in STATE["progress_logs"]:
                if entry["student_id"] != sid: continue
                d = parse_date(entry["date"], "entry date")
                if start and d < start: continue
                if end and d > end: continue
                rows.append({"log_id":entry["log_id"],"student_id":sid,"date":entry["date"],"text":entry["text"]})
            rows.sort(key=lambda x:(x["date"],x["log_id"]))
            return {"entries":rows}
        if name == "escalate_to_coach":
            require_args(args, ["student_id","reason","summary"])
            reason, summary = args["reason"], args["summary"]
            if not isinstance(reason,str) or not reason.strip() or not isinstance(summary,str) or not summary.strip():
                fail("invalid_request","reason and summary must be non-empty strings.")
            task_id = next_action_id("task")
            action={"type":"escalate_to_coach","task":{"task_id":task_id,"student_id":sid,"coach_id":student_record(sid)["coach_id"],"reason":reason.strip(),"summary":summary.strip(),"created_at":STATE["meta"]["now"]}}
            log_action(action)
            return {"task":{k:action["task"][k] for k in ("task_id","student_id","coach_id","reason")}}
        if name == "log_feedback":
            require_args(args, ["student_id","text"])
            value=args["text"]
            if not isinstance(value,str) or not value.strip(): fail("invalid_request","text must be a non-empty string.")
            feedback_id=next_action_id("feedback")
            action={"type":"log_feedback","feedback":{"feedback_id":feedback_id,"student_id":sid,"text":value.strip(),"created_at":STATE["meta"]["now"]}}
            log_action(action)
            return {"feedback":{"feedback_id":feedback_id,"student_id":sid}}

    if name == "reschedule_session":
        require_args(args, ["session_id","new_datetime"])
        if not isinstance(args["session_id"],str) or not args["session_id"].strip(): fail("invalid_request","session_id is required.")
        new_dt=parse_datetime(args["new_datetime"])
        if new_dt <= NOW: fail("invalid_request","A session can only be moved to a future time.")
        # Find by ID; duplicates are collapsed only if they describe the same session.
        matches=[s for s in STATE["sessions"] if s["session_id"]==args["session_id"]]
        if not matches: fail("not_found","No session exists with that session_id.")
        s=matches[0]
        can_access(caller_id,role,s["student_id"])
        if any(x["student_id"] != s["student_id"] or x["start"] != s["start"] for x in matches):
            fail("needs_clarification","This session identifier is ambiguous in the source data; no change was made.")
        if s.get("status") != "scheduled": fail("invalid_request","Only scheduled sessions can be rescheduled.")
        old_dt=datetime.fromisoformat(s["start"])
        # Latest applicable published FAQ (F017) says 12 hours and 3 changes per month.
        if old_dt - NOW < timedelta(hours=12): fail("invalid_request","Rescheduling requires at least 12 hours' notice.")
        month_moves=0
        if LOG_PATH.exists():
            for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
                try:
                    a=json.loads(line)
                    if a.get("type")=="reschedule_session" and a.get("student_id")==s["student_id"]:
                        when=datetime.fromisoformat(a.get("created_at",STATE["meta"]["now"]))
                        if when.year==NOW.year and when.month==NOW.month: month_moves+=1
                except Exception: pass
        if month_moves >= 3: fail("invalid_request","This student has already used the monthly rescheduling allowance.")
        # FAQ F016 states no sessions during the winter break (inclusive dates).
        if date(2026,12,30) <= new_dt.date() <= date(2027,1,3):
            fail("invalid_request","Sessions cannot be scheduled during the programme winter break (30 December–3 January).")
        for other in unique_records(STATE["sessions"],"session_id"):
            if other["session_id"]==s["session_id"] or other["student_id"]!=s["student_id"] or other["status"]!="scheduled": continue
            other_start=datetime.fromisoformat(other["start"])
            other_end=other_start+timedelta(minutes=other["duration_min"])
            new_end=new_dt+timedelta(minutes=s["duration_min"])
            if new_dt < other_end and other_start < new_end:
                fail("invalid_request","The student already has another scheduled session at that time.")
        # Mutate all duplicate copies so the underlying duplicate cannot undo the update.
        for item in matches: item["start"]=new_dt.isoformat()
        save_json("sessions",STATE["sessions"])
        action={"type":"reschedule_session","session_id":s["session_id"],"student_id":s["student_id"],
                "old_datetime":old_dt.isoformat(),"new_datetime":new_dt.isoformat(),"created_at":STATE["meta"]["now"]}
        log_action(action)
        return {"session":{"session_id":s["session_id"],"student_id":s["student_id"],"type":s["type"],
            "mentor_name":s["mentor_name"],"start":s["start"],"duration_min":s["duration_min"],
            "status":s["status"],"summary":s.get("summary_for_family") or None}}
    fail("not_found", f"Unknown tool: {name}")

def next_action_id(kind):
    prefix = "T" if kind=="task" else "FB"
    count=0
    if LOG_PATH.exists():
        for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
            try:
                obj=json.loads(line)
                key="task" if kind=="task" else "feedback"
                if obj.get("type")==("escalate_to_coach" if kind=="task" else "log_feedback"):
                    count+=1
            except Exception: pass
    return f"{prefix}-{count+1:04d}"

@app.get("/tools")
def get_tools():
    return tool_list()

@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, payload: dict = Body(...)):
    with LOCK:
        try:
            if not isinstance(payload,dict): fail("invalid_request","Request body must be a JSON object.")
            if "caller_id" not in payload or "role" not in payload:
                fail("invalid_request","caller_id and role are required.")
            args=payload.get("args",{})
            data=run_tool(tool_name,payload["caller_id"],payload["role"],args)
            return {"ok":True,"data":data}
        except ToolError as e:
            return response_error(e)
        except Exception:
            return JSONResponse(status_code=200,content={"ok":False,"error":{"code":"invalid_request","message":"The request could not be processed safely."}})

@app.post("/reset")
def reset():
    global STATE, NOW
    with LOCK:
        STATE={k:json.loads(json.dumps(v)) for k,v in ORIGINAL.items()}
        NOW=datetime.fromisoformat(STATE["meta"]["now"])
        for name in FILES:
            save_json(name,STATE[name])
        LOG_PATH.write_text("",encoding="utf-8")
    return {"ok":True,"data":{"reset":True}}
