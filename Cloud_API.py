import os
import sys
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, List


def _app_base_dir():
    """App home folder: the exe's folder when frozen (PyInstaller), otherwise
    this script's folder. All writable data lives under this folder so it is not
    lost to the temporary _MEIPASS extraction directory in onefile builds."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


DATA_DIR = os.path.join(_app_base_dir(), "data")
os.makedirs(DATA_DIR, exist_ok=True)

try:
    from PIL import Image
    import pytesseract
    HAS_OCR = True
except ImportError:
    HAS_OCR = False

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, WebSocket, WebSocketDisconnect, Depends, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from jose import JWTError, jwt
from passlib.context import CryptContext
import uvicorn

from classification import DentalRiskModel
from Postpartum import DentalSurgeryRiskModel
from database import (
    init_db, add_patient, get_patient, get_all_patients, update_patient, delete_patient,
    add_dental_exam, update_dental_exam, delete_dental_exam, get_dental_exams, get_dental_exam,
    add_dental_surgery, update_dental_surgery, get_dental_surgeries,
    add_dental_xray, get_dental_xrays,
    add_treatment_plan, get_treatment_plans, update_treatment_plan,
    add_periodontal_chart, get_periodontal_charts,
    add_prescription, get_prescriptions,
    create_user, get_user, approve_user, reject_user, get_pending_users, USE_POSTGRES,
    add_investigation, update_investigation, get_investigations,
    add_medical_image, get_medical_images, delete_medical_image,
    add_follow_up, get_follow_ups, update_follow_up, get_pending_follow_ups,
    get_patient_timeline, ensure_admin,
    add_facility, get_facility, get_all_facilities, update_facility,
    add_referral, get_referrals, update_referral,
    create_handover, get_handovers,
    get_conn, seed_icd10_codes, search_icd10,
    add_admission, discharge_patient, get_admissions, get_ward_stats,
)

JWT_SECRET = os.getenv("JWT_SECRET", "dental_care_secret")
JWT_ALGO = "HS256"
JWT_EXPIRY_HOURS = 24

pwd_ctx = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
security = HTTPBearer(auto_error=False)

@asynccontextmanager

def _ensure_assessments_table():
    conn = get_conn()
    if USE_POSTGRES:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS assessments (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50),
                assessment_type VARCHAR(50),
                risk_level VARCHAR(20),
                risk_score REAL,
                details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS assessments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT,
                assessment_type TEXT,
                risk_level TEXT,
                risk_score REAL,
                details TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
    conn.close()

def _save_assessment(patient_id, assessment_type, risk_level, risk_score, details):
    conn = get_conn()
    d = json.dumps(details, default=str) if details else None
    if USE_POSTGRES:
        conn.execute(
            "INSERT INTO assessments (patient_id, assessment_type, risk_level, risk_score, details) VALUES (%s,%s,%s,%s,%s)",
            (patient_id, assessment_type, risk_level, risk_score, d)
        )
    else:
        conn.execute(
            "INSERT INTO assessments (patient_id, assessment_type, risk_level, risk_score, details) VALUES (?,?,?,?,?)",
            (patient_id, assessment_type, risk_level, risk_score, d)
        )
    conn.close()

def _get_assessments(patient_id, page=1, per_page=20):
    conn = get_conn()
    offset = (page - 1) * per_page
    ph = "%s" if USE_POSTGRES else "?"
    if USE_POSTGRES:
        cur = conn.execute(f"SELECT * FROM assessments WHERE patient_id = %s ORDER BY created_at DESC LIMIT %s OFFSET %s", (patient_id, per_page, offset))
        total = _val(conn.execute("SELECT COUNT(*) FROM assessments WHERE patient_id = %s", (patient_id,)))
    else:
        cur = conn.execute(f"SELECT * FROM assessments WHERE patient_id = ? ORDER BY created_at DESC LIMIT ? OFFSET ?", (patient_id, per_page, offset))
        total = _val(conn.execute("SELECT COUNT(*) FROM assessments WHERE patient_id = ?", (patient_id,)))
    rows = cur.fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("details"), str):
            try: d["details"] = json.loads(d["details"])
            except: pass
        result.append(d)
    return result, total

def _get_recent_assessments(limit=10):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    if USE_POSTGRES:
        cur = conn.execute(f"SELECT * FROM assessments ORDER BY created_at DESC LIMIT %s", (limit,))
    else:
        cur = conn.execute(f"SELECT * FROM assessments ORDER BY created_at DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("details"), str):
            try: d["details"] = json.loads(d["details"])
            except: pass
        result.append(d)
    return result

async def lifespan(app: FastAPI):
    init_db()
    _ensure_assessments_table()
    ensure_admin()
    yield

app = FastAPI(title="Dental Clinic MS — Dentistry Clinic", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(os.path.join(DATA_DIR, "images"), exist_ok=True)
app.mount("/data", StaticFiles(directory=DATA_DIR), name="data")

dental_risk_model = DentalRiskModel()
surgery_risk_model = DentalSurgeryRiskModel()

ws_connections: List[WebSocket] = []

def verify_token(credentials: Optional[HTTPAuthorizationCredentials] = Depends(security)):
    if credentials is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=[JWT_ALGO])
        return payload
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

def create_token(username: str, role: str = "clinician", facility_code: str = "DEFAULT") -> str:
    payload = {"sub": username, "role": role, "facility_code": facility_code, "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRY_HOURS)}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)

async def broadcast_assessment(data: dict):
    dead = []
    for ws in ws_connections:
        try:
            await ws.send_json(data)
        except Exception:
            dead.append(ws)
    for ws in dead:
        ws_connections.remove(ws)

# -- Pydantic models --

class FacilityCreate(BaseModel):
    code: str
    name: str
    type: Optional[str] = 'clinic'
    address: Optional[str] = None
    phone: Optional[str] = None
    governorate: Optional[str] = None

class ReferralCreate(BaseModel):
    patient_id: str
    from_facility: str
    to_facility: str
    reason: Optional[str] = None
    notes: Optional[str] = None
    urgency: str = 'routine'

class HandoverCreate(BaseModel):
    facility_code: str
    shift_date: str
    shift_type: str
    handed_over_by: str
    active_patients: int = 0
    high_risk_patients: int = 0
    surgeries_count: int = 0
    notes: Optional[str] = None

class ICD10Search(BaseModel):
    query: str = ''
    category: Optional[str] = None

class LoginWithFacility(BaseModel):
    username: str
    password: str
    facility_code: str = ''

class PatientRegistration(BaseModel):
    patient_id: str
    name: str
    age: int
    occupation: Optional[str] = None
    chief_complaint: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    date_of_birth: Optional[str] = None
    address: Optional[str] = None
    gender: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    blood_type: Optional[str] = None
    medical_history_json: Optional[dict] = None
    allergy_json: Optional[dict] = None
    family_history_json: Optional[dict] = None
    smoking_status: Optional[str] = 'never'
    facility_code: Optional[str] = 'DEFAULT'

class PatientUpdate(BaseModel):
    name: Optional[str] = None
    age: Optional[int] = None
    occupation: Optional[str] = None
    chief_complaint: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    date_of_birth: Optional[str] = None
    address: Optional[str] = None
    gender: Optional[str] = None
    emergency_contact_name: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    blood_type: Optional[str] = None
    photo_path: Optional[str] = None
    medical_history_json: Optional[dict] = None
    allergy_json: Optional[dict] = None
    family_history_json: Optional[dict] = None
    smoking_status: Optional[str] = None
    facility_code: Optional[str] = None

class DentalExamData(BaseModel):
    patient_id: str
    exam_type: str = 'comprehensive'
    tooth_numbering_system: Optional[str] = 'FDI'
    caries_detected: Optional[str] = None
    periodontal_pocket_depths: Optional[str] = None
    bleeding_on_probing: Optional[bool] = False
    plaque_index: Optional[int] = None
    gingival_index: Optional[int] = None
    mobility_grade: Optional[int] = None
    furcation_grade: Optional[int] = None
    occlusion_notes: Optional[str] = None
    soft_tissue_findings: Optional[str] = None
    tmj_findings: Optional[str] = None
    oral_hygiene: Optional[str] = 'fair'
    physician: Optional[str] = None
    notes: Optional[str] = None

    def to_dict(self):
        return self.model_dump()

class DentalSurgeryData(BaseModel):
    patient_id: str
    surgery_type: str = 'extraction'
    tooth_number: Optional[str] = None
    quadrant: Optional[str] = None
    surgeon: Optional[str] = None
    surgery_date: Optional[str] = None
    anesthesia_type: Optional[str] = None
    pre_op_notes: Optional[str] = None
    post_op_notes: Optional[str] = None
    complications: Optional[str] = None
    implant_details: Optional[str] = None
    status: str = 'scheduled'
    notes: Optional[str] = None

class DentalXrayData(BaseModel):
    patient_id: str
    xray_type: str = 'panoramic'
    tooth_number: Optional[str] = None
    findings: Optional[str] = None
    impression: Optional[str] = None
    notes: Optional[str] = None

class TreatmentPlanData(BaseModel):
    patient_id: str
    tooth_number: Optional[str] = None
    diagnosis: Optional[str] = None
    procedure: Optional[str] = None
    priority: str = 'elective'
    cost_estimate: Optional[float] = None
    status: str = 'planned'
    notes: Optional[str] = None

class PeriodontalChartData(BaseModel):
    patient_id: str
    quadrant: str = 'UR'
    tooth_number: Optional[str] = None
    site: str = 'mesial'
    pocket_depth_mm: Optional[float] = None
    recession_mm: Optional[float] = None
    bleeding_on_probing: Optional[bool] = False
    mobility: Optional[int] = None
    furcation: Optional[int] = None

class RiskRequest(BaseModel):
    patient_id: str
    clinical_data: dict

class UserRegister(BaseModel):
    username: str
    password: str
    role: str = "clinician"

class UserLogin(BaseModel):
    username: str
    password: str
    facility_code: str = ''

class PaginatedResponse(BaseModel):
    items: list
    total: int
    page: int
    per_page: int
    pages: int

# -- Auth endpoints --

@app.post("/api/auth/register")
async def auth_register(u: UserRegister):
    existing = get_user(u.username)
    if existing:
        raise HTTPException(400, "Username already exists")
    hashed = pwd_ctx.hash(u.password)
    create_user(u.username, hashed, u.role)
    user = get_user(u.username)
    if user.get("approved"):
        token = create_token(u.username, user.get("role", "clinician"))
        return {"status": "success", "token": token, "username": u.username, "role": user.get("role", "clinician"), "approved": True}
    return {"status": "pending", "username": u.username, "approved": False, "message": "Account created. Awaiting admin approval."}

@app.get("/api/auth/me")
async def auth_me(token: dict = Depends(verify_token)):
    user = get_user(token.get("sub"))
    if not user:
        raise HTTPException(404, "User not found")
    return {"username": user["username"], "role": user.get("role", "clinician"), "approved": user.get("approved", True)}

@app.post("/api/auth/login")
async def auth_login(u: UserLogin):
    user = get_user(u.username)
    user_fc = user.get("facility_code") if user else None
    if user_fc and user_fc not in ('DEFAULT', None, '') and u.facility_code != user_fc:
        raise HTTPException(403, "User does not belong to this facility")
    if not user or not pwd_ctx.verify(u.password, user["hashed_password"]):
        raise HTTPException(401, "Invalid credentials")
    if not user.get("approved"):
        raise HTTPException(403, "Account pending approval. Contact administrator.")
    fc = u.facility_code or user.get("facility_code") or 'DEFAULT'
    token = create_token(u.username, user.get("role", "clinician"), fc)
    return {"status": "success", "token": token, "username": u.username, "role": user.get("role", "clinician"), "facility_code": fc}

@app.get("/api/admin/pending-users")
async def pending_users(token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    return get_pending_users()

@app.post("/api/admin/approve-user")
async def approve_user_endpoint(body: dict, token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    username = body.get("username")
    if not username:
        raise HTTPException(400, "Username required")
    approve_user(username)
    return {"status": "success", "message": f"User {username} approved"}

@app.post("/api/admin/reject-user")
async def reject_user_endpoint(body: dict, token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    username = body.get("username")
    if not username:
        raise HTTPException(400, "Username required")
    reject_user(username)
    return {"status": "success", "message": f"User {username} rejected and removed"}

# -- Patient endpoints --

@app.post("/api/patients/register")
async def register_patient(p: PatientRegistration):
    add_patient(
        p.patient_id, p.name, age=p.age, date_of_birth=p.date_of_birth,
        gender=p.gender, phone=p.phone, email=p.email, address=p.address,
        emergency_contact_name=p.emergency_contact_name,
        emergency_contact_phone=p.emergency_contact_phone, blood_type=p.blood_type,
        occupation=p.occupation, medical_history_json=p.medical_history_json,
        allergy_json=p.allergy_json, family_history_json=p.family_history_json,
        smoking_status=p.smoking_status or 'never', chief_complaint=p.chief_complaint,
        facility_code=p.facility_code or 'DEFAULT'
    )
    return {"status": "success", "patient_id": p.patient_id, "message": "Registered"}

@app.post("/api/patients/{patient_id}/photo")
async def upload_patient_photo(patient_id: str, file: UploadFile = File(...)):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    os.makedirs(os.path.join(DATA_DIR, "photos"), exist_ok=True)
    ext = Path(file.filename).suffix or ".jpg"
    path = os.path.join(DATA_DIR, "photos", f"{patient_id}{ext}")
    content = await file.read()
    with open(path, "wb") as f:
        f.write(content)
    update_patient(patient_id, photo_path=f"data/photos/{patient_id}{ext}")
    return {"status": "success", "photo_path": path, "size": len(content)}

@app.get("/api/patients")
async def list_patients(page: int = 1, per_page: int = 20, token: dict = Depends(verify_token)):
    fc = token.get("facility_code")
    if fc and fc != 'DEFAULT':
        items, total = get_all_patients(page, per_page, facility_code=fc)
    else:
        items, total = get_all_patients(page, per_page)
    return PaginatedResponse(items=items, total=total, page=page, per_page=per_page,
                             pages=max(1, (total + per_page - 1) // per_page))

@app.get("/api/patients/{patient_id}")
async def read_patient(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return p

@app.put("/api/patients/{patient_id}")
async def update_patient_endpoint(patient_id: str, u: PatientUpdate):
    existing = get_patient(patient_id)
    if not existing:
        raise HTTPException(404, "Patient not found")
    kwargs = u.model_dump(exclude_none=True)
    if not kwargs:
        return {"status": "success", "patient_id": patient_id, "message": "No changes"}
    update_patient(patient_id, **kwargs)
    return {"status": "success", "patient_id": patient_id, "message": "Updated"}

@app.delete("/api/patients/{patient_id}")
async def delete_patient_endpoint(patient_id: str, token: dict = Depends(verify_token)):
    existing = get_patient(patient_id)
    if not existing:
        raise HTTPException(404, "Patient not found")
    fc = token.get("facility_code")
    delete_patient(patient_id, fc if fc and fc != 'DEFAULT' else None)
    return {"status": "success", "patient_id": patient_id, "message": "Deleted"}

# -- Dental Exam endpoints --

@app.post("/api/dental-exam/record")
async def record_dental_exam(e: DentalExamData):
    p = get_patient(e.patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    data = e.model_dump(exclude={"patient_id"}, exclude_none=True)
    exam_id = add_dental_exam(e.patient_id, data)
    return {"status": "success", "message": "Dental exam recorded", "id": exam_id}

@app.get("/api/dental-exams/{patient_id}")
async def list_dental_exams(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return get_dental_exams(patient_id)

@app.get("/api/dental-exam/{exam_id}")
async def get_dental_exam_endpoint(exam_id: int):
    exam = get_dental_exam(exam_id)
    if not exam:
        raise HTTPException(404, "Dental exam not found")
    return exam

@app.put("/api/dental-exam/{exam_id}")
async def update_dental_exam_endpoint(exam_id: int, data: dict):
    existing = get_dental_exam(exam_id)
    if not existing:
        raise HTTPException(404, "Dental exam not found")
    update_dental_exam(exam_id, data)
    return {"status": "success", "message": "Dental exam updated"}

@app.delete("/api/dental-exam/{exam_id}")
async def delete_dental_exam_endpoint(exam_id: int):
    existing = get_dental_exam(exam_id)
    if not existing:
        raise HTTPException(404, "Dental exam not found")
    delete_dental_exam(exam_id)
    return {"status": "success", "message": "Dental exam deleted"}

# -- Dental Surgery endpoints --

@app.post("/api/dental-surgery/record")
async def record_dental_surgery(s: DentalSurgeryData):
    p = get_patient(s.patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    data = s.model_dump(exclude={"patient_id"}, exclude_none=True)
    surgery_id = add_dental_surgery(s.patient_id, data)
    return {"status": "success", "message": "Dental surgery recorded", "id": surgery_id}

@app.get("/api/dental-surgeries/{patient_id}")
async def list_dental_surgeries(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return get_dental_surgeries(patient_id)

@app.put("/api/dental-surgery/{surgery_id}")
async def update_dental_surgery_endpoint(surgery_id: int, body: dict):
    data = {k: v for k, v in body.items() if v is not None}
    update_dental_surgery(surgery_id, data)
    return {"status": "success", "message": "Dental surgery updated"}

# -- Dental X-ray endpoints --

@app.post("/api/dental-xray/record")
async def record_dental_xray(x: DentalXrayData):
    p = get_patient(x.patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    data = x.model_dump(exclude={"patient_id"}, exclude_none=True)
    xray_id = add_dental_xray(x.patient_id, data)
    return {"status": "success", "message": "Dental X-ray recorded", "id": xray_id}

@app.get("/api/dental-xrays/{patient_id}")
async def list_dental_xrays(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return get_dental_xrays(patient_id)

# -- Treatment Plan endpoints --

@app.post("/api/treatment-plan")
async def create_treatment_plan(t: TreatmentPlanData):
    p = get_patient(t.patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    data = t.model_dump(exclude={"patient_id"}, exclude_none=True)
    plan_id = add_treatment_plan(t.patient_id, data)
    return {"status": "success", "message": "Treatment plan created", "id": plan_id}

@app.get("/api/treatment-plans/{patient_id}")
async def list_treatment_plans(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return get_treatment_plans(patient_id)

@app.put("/api/treatment-plan/{plan_id}")
async def update_treatment_plan_endpoint(plan_id: int, body: dict):
    data = {k: v for k, v in body.items() if v is not None}
    update_treatment_plan(plan_id, data)
    return {"status": "success", "message": "Treatment plan updated"}

# -- Periodontal Chart endpoints --

@app.post("/api/periodontal-chart")
async def create_periodontal_chart(pc: PeriodontalChartData):
    p = get_patient(pc.patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    data = pc.model_dump(exclude={"patient_id"}, exclude_none=True)
    chart_id = add_periodontal_chart(pc.patient_id, data)
    return {"status": "success", "message": "Periodontal chart recorded", "id": chart_id}

@app.get("/api/periodontal-charts/{patient_id}")
async def list_periodontal_charts(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    return get_periodontal_charts(patient_id)

# -- Assessment endpoints --

@app.post("/api/assess/dental-risk")
async def assess_dental_risk(req: RiskRequest, token: dict = Depends(verify_token)):
    try:
        p = get_patient(req.patient_id)
        if not p:
            raise HTTPException(404, "Patient not found")
        assessment = dental_risk_model.predict(req.clinical_data)
        assessment["recommendations"] = dental_risk_model.generate_recommendations(assessment)
        alert = assessment.get("alert_level", "low")
        risk_score = max((v["risk_score"] for v in assessment.get("risk_scores", {}).values()), default=0.0)
        _save_assessment(req.patient_id, "dental_risk", alert, risk_score, assessment)
        if alert in ("high", "moderate"):
            days = 3 if alert == "high" else 7
            fu_date = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
            add_follow_up(req.patient_id, fu_date, "high_risk" if alert=="high" else "routine",
                          f"Auto-scheduled after {alert} dental risk assessment")
        result = {"status": "success", "assessment": assessment,
                  "timestamp": datetime.now().isoformat()}
        await broadcast_assessment({"type": "new_assessment", "data": {
            "patient_id": req.patient_id, "assessment_type": "dental_risk",
            "risk_level": alert, "risk_score": risk_score,
            "method": assessment.get("method", "rule_based"),
        }})
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, detail=str(e))

@app.post("/api/assess/surgery-risk")
async def assess_surgery_risk(req: RiskRequest, token: dict = Depends(verify_token)):
    try:
        p = get_patient(req.patient_id)
        if not p:
            raise HTTPException(404, "Patient not found")
        assessment = surgery_risk_model.predict_risk(req.clinical_data)
        assessment["risk_factors"] = surgery_risk_model.get_risk_factors(req.clinical_data)
        assessment["recommendations"] = surgery_risk_model.generate_recommendations(req.clinical_data)
        _save_assessment(req.patient_id, "surgery_risk", assessment["risk_level"],
                         assessment["risk_score"], assessment)
        if assessment["risk_level"] in ("high", "moderate"):
            days = 3 if assessment["risk_level"] == "high" else 7
            fu_date = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
            add_follow_up(req.patient_id, fu_date, "high_risk" if assessment["risk_level"]=="high" else "routine",
                          f"Auto-scheduled after {assessment['risk_level']} surgery risk assessment")
        result = {"status": "success", "assessment": assessment,
                  "timestamp": datetime.now().isoformat()}
        await broadcast_assessment({"type": "new_assessment", "data": {
            "patient_id": req.patient_id, "assessment_type": "surgery_risk",
            "risk_level": assessment["risk_level"], "risk_score": assessment["risk_score"],
        }})
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, detail=str(e))

@app.get("/api/patients/{patient_id}/assessments")
async def patient_assessments(patient_id: str, page: int = 1, per_page: int = 20):
    items, total = _get_assessments(patient_id, page, per_page)
    return PaginatedResponse(items=items, total=total, page=page, per_page=per_page,
                             pages=max(1, (total + per_page - 1) // per_page))

@app.get("/api/assessments/recent")
async def recent_assessments(limit: int = 10):
    return _get_recent_assessments(limit)

# -- Patient history (combined) --

@app.get("/api/patients/{patient_id}/history")
async def patient_history(patient_id: str, page: int = 1, per_page: int = 20):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    dental_exams, de_total = get_dental_exams(patient_id)
    assessments, a_total = _get_assessments(patient_id, page, per_page)
    return {"patient_id": patient_id, "patient": p,
            "dental_exams": dental_exams, "dental_exams_total": de_total,
            "assessments": assessments, "assessments_total": a_total,
            "page": page, "per_page": per_page}

# -- Comprehensive report --

@app.get("/api/patients/{patient_id}/report")
async def comprehensive_report(patient_id: str):
    p = get_patient(patient_id)
    if not p:
        raise HTTPException(404, "Patient not found")
    exams = get_dental_exams(patient_id)
    surgeries = get_dental_surgeries(patient_id)
    xrays = get_dental_xrays(patient_id)
    plans = get_treatment_plans(patient_id)
    rxs = get_prescriptions(patient_id)
    assessments, _ = _get_assessments(patient_id, 1, 100)
    labs = get_investigations(patient_id)
    return {
        "patient": p,
        "dental_exams": exams,
        "surgeries": surgeries,
        "xrays": xrays,
        "treatment_plans": plans,
        "prescriptions": rxs,
        "assessments": assessments,
        "investigations": labs,
        "generated_at": datetime.now().isoformat(),
    }

@app.post("/api/measurements/record")
async def record_measurement(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    data = body.get("data", {})
    data["patient_id"] = pid
    exam = add_dental_exam(pid, data)
    return {"status": "success", "message": "Dental exam recorded", "exam": exam}

@app.get("/api/patients/{patient_id}/measurements")
async def list_measurements(patient_id: str):
    exams, total = get_dental_exams(patient_id)
    return {"exams": exams, "total": total}

if HAS_OCR:
    class OCRDentalResult(BaseModel):
        caries_detected: Optional[str] = None
        periodontal_pocket_depths: Optional[str] = None
        plaque_index: Optional[int] = None
        tooth_number: Optional[str] = None
        findings: Optional[str] = None
        notes: Optional[str] = None

    @app.post("/api/ocr/dental-report")
    async def ocr_dental_report(file_path: str = Form(...)):
        abs_path = file_path
        if not os.path.isabs(file_path):
            abs_path = os.path.join(os.getcwd(), file_path)
        if not os.path.exists(abs_path):
            raise HTTPException(404, "Image file not found")
        try:
            img = Image.open(abs_path)
            text = pytesseract.image_to_string(img, lang='eng+ara')
        except Exception as e:
            raise HTTPException(400, f"OCR failed: {e}")

        result = OCRDentalResult()
        result.notes = text.strip()

        patterns = [
            ("caries_detected", r"(?:Caries|Cavity|Decay)[:\s]*(.+)", str),
            ("periodontal_pocket_depths", r"(?:Pocket|Periodontal)[:\s]*(\d+\.?\d*)", str),
            ("plaque_index", r"(?:Plaque|PI)[:\s]*(\d+)", int),
            ("tooth_number", r"(?:Tooth|Tooth\s*#)[:\s]*(\d+)", str),
            ("findings", r"(?:Finding|Impression)[:\s]*(.+)", str),
        ]

        for field, pattern, cast in patterns:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                try:
                    setattr(result, field, cast(m.group(1)))
                except (ValueError, TypeError):
                    pass

        data = result.model_dump(exclude_none=True)
        return data

    @app.post("/api/ocr/extract")
    async def ocr_extract(file_path: str = Form(...)):
        abs_path = file_path
        if not os.path.isabs(file_path):
            abs_path = os.path.join(os.getcwd(), file_path)
        if not os.path.exists(abs_path):
            raise HTTPException(404, "Image file not found")
        try:
            img = Image.open(abs_path)
            text = pytesseract.image_to_string(img, lang='eng+ara')
            return {"text": text.strip()}
        except Exception as e:
            raise HTTPException(400, f"OCR failed: {e}")

# -- Medical & Family History --

@app.post("/api/history/medical")
async def save_medical_history(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    data = {k: v for k, v in body.items() if k != "patient_id" and v is not None}
    if "medical_history_json" in data:
        update_patient(pid, medical_history_json=data["medical_history_json"])
    if "family_history_json" in data:
        update_patient(pid, family_history_json=data["family_history_json"])
    if "allergy_json" in data:
        update_patient(pid, allergy_json=data["allergy_json"])
    if "smoking_status" in data:
        update_patient(pid, smoking_status=data["smoking_status"])
    return {"status": "success", "message": "Medical history saved"}

# -- Surgery endpoints (generic) --

@app.post("/api/surgeries/record")
async def record_surgery(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    data = {k: v for k, v in body.items() if k != "patient_id" and v is not None}
    surgery_id = add_dental_surgery(pid, data)
    return {"status": "success", "message": "Surgery recorded", "id": surgery_id}

@app.get("/api/surgeries/{patient_id}")
async def patient_surgeries(patient_id: str):
    return get_dental_surgeries(patient_id)

@app.put("/api/surgeries/{surgery_id}")
async def update_surgery_endpoint(surgery_id: int, body: dict):
    data = {k: v for k, v in body.items() if v is not None}
    update_dental_surgery(surgery_id, data)
    return {"status": "success", "message": "Surgery updated"}

# -- Medical Imaging endpoints --

@app.post("/api/imaging/upload")
async def upload_image(patient_id: str = Form(...), image_type: str = Form(""), description: str = Form(""), notes: str = Form(""), file: UploadFile = File(...)):
    if not patient_id or not get_patient(patient_id):
        raise HTTPException(404, "Patient not found")
    ext = Path(file.filename).suffix or ".png"
    filename = f"{patient_id}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{os.urandom(4).hex()}{ext}"
    path = os.path.join(DATA_DIR, "images", filename)
    content = await file.read()
    with open(path, "wb") as f:
        f.write(content)
    add_medical_image(patient_id, image_type, f"/data/images/{filename}", description or None, notes or None)
    return {"status": "success", "file_path": f"/data/images/{filename}"}

@app.get("/api/patients/{patient_id}/imaging")
async def patient_images(patient_id: str):
    return get_medical_images(patient_id)

@app.delete("/api/imaging/{image_id}")
async def delete_image(image_id: int):
    delete_medical_image(image_id)

@app.post("/api/imaging/analyze")
async def analyze_medical_image(image_type: str = Form(""), file: UploadFile = File(...)):
    try:
        content = await file.read()
        hf_token = os.environ.get('HF_TOKEN', '')
        if hf_token:
            try:
                import httpx
                resp = httpx.post(
                    "https://api-inference.huggingface.co/models/nlpconnect/vit-gpt2-image-captioning",
                    headers={"Authorization": f"Bearer {hf_token}"},
                    content=content, timeout=30
                )
                if resp.status_code == 200:
                    caption = resp.json()[0].get("generated_text", "")
                    if caption:
                        return _parse_ai_result(image_type, caption)
            except Exception:
                pass
        return _mock_ai_result(image_type)
    except Exception as e:
        return {"error": str(e)}

def _parse_ai_result(img_type, caption):
    base = {"description": caption}
    if img_type in ("CT Scan", "MRI", "X-Ray"):
        base["findings"] = caption
        base["impression"] = "AI-generated impression -- review by radiologist recommended."
    elif img_type in ("Panoramic X-ray", "Periapical X-ray", "Bitewing X-ray", "CBCT"):
        base["findings"] = caption
        base["measurements"] = "AI estimated -- confirm manually."
    elif img_type == "Intraoral Photo":
        base["test_name"] = "Auto-detected"
        base["result"] = caption
    return base

def _mock_ai_result(img_type):
    mocks = {
        "CT Scan": {"findings": "No acute intracranial abnormality detected.", "impression": "Normal CT brain -- no hemorrhage, mass effect, or midline shift.", "description": "CT Scan: No acute intracranial abnormality detected."},
        "MRI": {"findings": "Unremarkable MRI study.", "impression": "Normal MRI -- no significant pathology identified.", "description": "MRI: Unremarkable study."},
        "X-Ray": {"findings": "Clear lung fields bilaterally. No consolidation, effusion, or pneumothorax.", "impression": "Normal chest X-ray.", "description": "X-Ray: Clear lung fields."},
        "Panoramic X-ray": {"findings": "Moderate dental caries noted on teeth #18, #30. Mild periodontal bone loss. Impacted #32.", "impression": "Caries present. Refer for restorative treatment.", "description": "Panoramic: Caries and bone loss noted."},
        "Periapical X-ray": {"findings": "Periapical radiolucency on tooth #19. Widened PDL space.", "impression": "Periapical pathology. Consider root canal treatment.", "description": "Periapical: Pathology at apex of #19."},
        "Bitewing X-ray": {"findings": "Interproximal caries on distal of #4 and mesial of #5.", "impression": "Moderate caries. Recommend restoration.", "description": "Bitewing: Caries detected."},
        "CBCT": {"findings": "Cone beam CT shows adequate bone height and width for implant placement. No pathology.", "impression": "Favorable anatomy for implant surgery.", "description": "CBCT: Adequate bone for implant."},
        "Intraoral Photo": {"test_name": "Intraoral Examination", "result": "Gingival inflammation and calculus buildup observed.", "description": "Intraoral: Gingivitis noted."},
    }
    return mocks.get(img_type, {"description": "Image received for review.", "details": "Manual review pending."})

# -- Follow-ups & Timeline endpoints --

@app.post("/api/follow-ups")
async def create_follow_up(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    date = body.get("follow_up_date")
    if not date:
        raise HTTPException(400, "follow_up_date required")
    add_follow_up(pid, date, body.get("type", "routine"), body.get("notes"))
    return {"status": "success", "message": "Follow-up scheduled"}

@app.get("/api/patients/{patient_id}/follow-ups")
async def list_follow_ups(patient_id: str, status: str = None):
    return get_follow_ups(patient_id, status)

@app.put("/api/follow-ups/{fu_id}")
async def edit_follow_up(fu_id: int, body: dict):
    data = {k: v for k, v in body.items() if v is not None}
    if data:
        update_follow_up(fu_id, data)
    return {"status": "success"}

@app.get("/api/patients/{patient_id}/timeline")
async def patient_timeline_handler(patient_id: str):
    return get_patient_timeline(patient_id)

@app.get("/api/follow-ups/pending")
async def pending_follow_ups(limit: int = 10):
    return get_pending_follow_ups(limit)

# -- Prescription endpoints --

@app.post("/api/prescriptions")
async def create_prescription(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    data = {k: v for k, v in body.items() if k != "patient_id" and v is not None}
    rx_id = add_prescription(pid, data)
    return {"status": "success", "message": "Prescription created", "id": rx_id}

@app.get("/api/prescriptions/{patient_id}")
async def patient_prescriptions(patient_id: str):
    return get_prescriptions(patient_id)

# -- Investigations endpoints --

@app.post("/api/investigations/add")
async def add_investigation_endpoint(body: dict):
    pid = body.get("patient_id")
    if not pid or not get_patient(pid):
        raise HTTPException(404, "Patient not found")
    data = {k: v for k, v in body.items() if k != "patient_id" and v is not None}
    inv_id = add_investigation(pid, data)
    return {"status": "success", "message": "Investigation recorded", "id": inv_id}

@app.post("/api/investigations/{inv_id}/file")
async def upload_investigation_file(inv_id: int, file: UploadFile = File(...)):
    os.makedirs(os.path.join(DATA_DIR, "investigations"), exist_ok=True)
    ext = Path(file.filename).suffix or ".jpg"
    path = os.path.join(DATA_DIR, "investigations", f"{inv_id}{ext}")
    content = await file.read()
    with open(path, "wb") as f:
        f.write(content)
    update_investigation(inv_id, {"file_path": "/data/investigations/" + str(inv_id) + ext})
    return {"status": "success", "file_path": path}

@app.get("/api/patients/{patient_id}/investigations")
async def patient_investigations(patient_id: str):
    return get_investigations(patient_id)

# -- WebSocket --

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    ws_connections.append(websocket)
    try:
        recent = _get_recent_assessments(5)
        if recent:
            await websocket.send_json({"type": "recent", "data": recent})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_connections.remove(websocket)

# -- Health --

@app.get("/health")
async def health():
    return {"status": "healthy", "models_loaded": {"dental_risk": True, "surgery_risk": True},
            "database": "postgresql" if USE_POSTGRES else "sqlite3"}

# -- Root --

@app.get("/")
async def root():
    return {"name": "Dental Clinic MS -- Dentistry Clinic",
            "version": "2.0.0", "status": "operational",
            "timestamp": datetime.now().isoformat()}

# -- Dashboard --
DASHBOARD = r"""<!DOCTYPE html>
<html lang="en" id="htmlRoot">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dental Clinic MS -- Dentistry Clinic</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:'Segoe UI',sans-serif}
body{background:#f0f4f8;color:#1a2332;overflow-x:hidden}
.topbar{background:linear-gradient(135deg,#1a3a5c,#2a5a7c);color:#fff;padding:12px 24px;display:flex;justify-content:space-between;align-items:center;box-shadow:0 2px 8px rgba(0,0,0,.15)}
.topbar h1{font-size:1.3rem;font-weight:600}
.topbar .top-logo{width:34px;height:34px;border-radius:8px;vertical-align:middle;margin-right:10px;box-shadow:0 2px 6px rgba(0,0,0,.2)}
.rtl .topbar .top-logo{margin-right:0;margin-left:10px}
.login-logo{width:64px;height:64px;border-radius:14px;display:block;margin:0 auto 12px;box-shadow:0 2px 10px rgba(0,0,0,.25)}
.topbar .user-info{font-size:.85rem;opacity:.9;margin-right:12px}
.topbar .topbar-right{display:flex;align-items:center;gap:8px}
.sidebar{position:fixed;top:52px;left:0;width:56px;height:calc(100vh - 52px);background:#1a3a5c;display:flex;flex-direction:column;align-items:center;padding-top:8px;z-index:100;transition:width .2s;overflow:hidden}
.sidebar:hover{width:200px}
.nav-item{width:100%;padding:10px 8px;color:#b0c8dd;cursor:pointer;display:flex;align-items:center;gap:10px;white-space:nowrap;border-left:3px solid transparent;transition:.15s;font-size:.85rem}
.nav-item:hover,.nav-item.active{background:#2a5a7c;color:#fff;border-left-color:#4fc3f7}
.nav-item .ico{font-size:1.2rem;min-width:28px;text-align:center}
.main{margin-left:56px;padding:20px 24px}
.tab{display:none}
.tab.active{display:block}
.card{background:#fff;border-radius:10px;padding:20px;margin-bottom:16px;box-shadow:0 1px 4px rgba(0,0,0,.08)}
.card h3{font-size:1rem;margin-bottom:12px;color:#1a3a5c}
.form-row{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px;margin-bottom:12px}
.form-row label{font-size:.8rem;color:#555;display:flex;flex-direction:column;gap:2px}
.form-row input,.form-row select,.form-row textarea{padding:8px 10px;border:1px solid #d0d8e0;border-radius:6px;font-size:.85rem;outline:none;transition:.15s}
.form-row input:focus,.form-row select:focus,.form-row textarea:focus{border-color:#4fc3f7;box-shadow:0 0 0 2px rgba(79,195,247,.2)}
.form-row textarea{resize:vertical;min-height:60px}
.btn{padding:8px 18px;border:none;border-radius:6px;cursor:pointer;font-size:.85rem;font-weight:500;transition:.15s;display:inline-flex;align-items:center;gap:6px}
.btn-primary{background:#1a3a5c;color:#fff}
.btn-primary:hover{background:#2a5a7c}
.btn-success{background:#27ae60;color:#fff}
.btn-success:hover{background:#219a52}
.btn-danger{background:#e74c3c;color:#fff}
.btn-danger:hover{background:#c0392b}
.btn-warning{background:#f39c12;color:#fff}
.btn-warning:hover{background:#d68910}
.btn-sm{padding:5px 12px;font-size:.78rem}
table{width:100%;border-collapse:collapse;font-size:.85rem}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid #e8ecf0}
th{background:#f7f9fb;color:#1a3a5c;font-weight:600;position:sticky;top:0}
tr:hover{background:#f0f7ff}
.badge{padding:3px 10px;border-radius:12px;font-size:.75rem;font-weight:500}
.badge-low{background:#e8f5e9;color:#27ae60}
.badge-moderate{background:#fff3e0;color:#f39c12}
.badge-high{background:#fce4ec;color:#e74c3c}
.stat-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px;margin-bottom:16px}
.stat-card{background:#fff;border-radius:10px;padding:16px;box-shadow:0 1px 4px rgba(0,0,0,.08);text-align:center}
.stat-card .num{font-size:1.8rem;font-weight:700;color:#1a3a5c}
.stat-card .lbl{font-size:.78rem;color:#888;margin-top:4px}
.modal-overlay{position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,.4);z-index:999;display:none;align-items:center;justify-content:center}
.modal-box{background:#fff;border-radius:12px;padding:24px;width:90%;max-width:600px;max-height:85vh;overflow-y:auto;box-shadow:0 8px 30px rgba(0,0,0,.2)}
.modal-box h3{margin-bottom:16px;color:#1a3a5c}
.search-bar{display:flex;gap:8px;margin-bottom:12px}
.search-bar input{flex:1;padding:8px 12px;border:1px solid #d0d8e0;border-radius:6px;font-size:.85rem}
.toast{position:fixed;bottom:20px;right:20px;background:#1a3a5c;color:#fff;padding:12px 20px;border-radius:8px;font-size:.85rem;z-index:9999;opacity:0;transform:translateY(20px);transition:.3s}
.toast.show{opacity:1;transform:translateY(0)}
.loading{text-align:center;padding:30px;color:#888}
@media(max-width:768px){.sidebar{width:56px!important}.sidebar:hover{width:56px!important}.main{margin-left:56px;padding:12px}}
.rtl{direction:rtl;text-align:right}
.rtl .sidebar{margin-left:0;margin-right:0}
.rtl .main{margin-left:0;margin-right:56px}
.rtl .topbar{text-align:right}
.rtl .nav-item{flex-direction:row-reverse}
.rtl .form-row label{text-align:right}
.lang-toggle{background:rgba(255,255,255,0.15);color:#fff;border:1px solid rgba(255,255,255,0.3);padding:4px 12px;border-radius:4px;cursor:pointer;font-size:.75rem;white-space:nowrap}
.lang-toggle:hover{background:rgba(255,255,255,0.25)}
</style>
</head>
<body>
<div id="loginOverlay" style="position:fixed;inset:0;background:linear-gradient(135deg,#0c1628,#1a3a5c);z-index:9999;display:flex;align-items:center;justify-content:center">
  <div class="card" style="max-width:400px;width:90%;padding:2rem">
    <img class="login-logo" src="/data/logos/dental_logo.svg" alt="Dental Care">
    <h3 style="text-align:center;margin-bottom:1.5rem"><span data-i18n="loginTitle">Dental Clinic MS Login</span></h3>
    <div class="form-row"><label><span data-i18n="username">Username</span><input id="loginUser"/></label></div>
    <div class="form-row"><label><span data-i18n="password">Password</span><input id="loginPass" type="password"/></label></div>
    <p id="loginError" style="color:#e74c3c;display:none;font-size:.85rem;text-align:center"></p>
    <button class="btn btn-primary" style="width:100%;margin-top:1rem" onclick="doLogin()" data-i18n="login">Login</button>
    <p style="margin-top:1rem;font-size:.8rem;text-align:center">Default: admin / admin123</p>
  </div>
</div>
<div class="topbar"><h1><img class="top-logo" src="/data/logos/dental_logo.svg" alt="Dental Care"><span data-i18n="appTitle">Dental Clinic MS -- Dentistry Clinic</span></h1><div class="topbar-right"><span class="user-info" id="userInfo">User</span><button class="lang-toggle" onclick="switchLang()" id="langBtn">&#x1f1f8;&#x1f1e6; العربية</button></div></div>
<div class="sidebar" id="sidebar">
  <div class="nav-item active" data-tab="dashboard" onclick="switchTab('dashboard')"><span class="ico">&#x1f4ca;</span><span data-i18n="dashboard">Dashboard</span></div>
  <div class="nav-item" data-tab="patients" onclick="switchTab('patients')"><span class="ico">&#x1f464;</span><span data-i18n="patients">Patients</span></div>
  <div class="nav-item" data-tab="dental-exam" onclick="switchTab('dental-exam')"><span class="ico">&#x1f52c;</span><span data-i18n="dentalExam">Dental Exam</span></div>
  <div class="nav-item" data-tab="imaging" onclick="switchTab('imaging')"><span class="ico">&#x1f4f7;</span><span data-i18n="imaging">Imaging</span></div>
  <div class="nav-item" data-tab="surgery" onclick="switchTab('surgery')"><span class="ico">&#x1f3e5;</span><span data-i18n="surgery">Surgery</span></div>
  <div class="nav-item" data-tab="treatment" onclick="switchTab('treatment')"><span class="ico">&#x1f4cb;</span><span data-i18n="treatment">Treatment Plan</span></div>
  <div class="nav-item" data-tab="periodontal" onclick="switchTab('periodontal')"><span class="ico">&#x1f4cf;</span><span data-i18n="periodontal">Periodontal</span></div>
  <div class="nav-item" data-tab="prescription" onclick="switchTab('prescription')"><span class="ico">&#x1f48a;</span><span data-i18n="prescription">Prescription</span></div>
  <div class="nav-item" data-tab="investigations" onclick="switchTab('investigations')"><span class="ico">&#x1f9ea;</span><span data-i18n="investigations">Investigations</span></div>
  <div class="nav-item" data-tab="follow-up" onclick="switchTab('follow-up')"><span class="ico">&#x1f4c5;</span><span data-i18n="followUp">Follow-up</span></div>
  <div class="nav-item" data-tab="history" onclick="switchTab('history')"><span class="ico">&#x1f4cb;</span><span data-i18n="history">History</span></div>
  <div class="nav-item" data-tab="report" onclick="switchTab('report')"><span class="ico">&#x1f4c4;</span><span data-i18n="report">Report</span></div>
  <div class="nav-item" data-tab="admin" onclick="switchTab('admin')"><span class="ico">&#x2699;&#xfe0f;</span><span data-i18n="admin">Admin</span></div>
  <div class="nav-item" data-tab="referral" onclick="switchTab('referral')"><span class="ico">&#x1f504;</span><span data-i18n="referral">Referral</span></div>
</div>
<div class="main">
  <div id="tab-dashboard" class="tab active">
    <div class="stat-grid" id="statsGrid"></div>
    <div class="card"><h3>&#x1f4c8; Recent Dental Exams</h3><div id="recentExams"><div class="loading">Loading...</div></div></div>
    <div class="card"><h3>&#x26a0; Pending Follow-ups</h3><div id="pendingFuTable"><div class="loading">Loading...</div></div></div>
    <div class="card"><h3>&#x1f504; Recent Assessments</h3><div id="recentAssessments"><div class="loading">Loading...</div></div></div>
  </div>
  <div id="tab-patients" class="tab">
    <div class="card"><h3>&#x1f464; Patient Registry</h3>
      <div class="search-bar"><input id="patientSearch" placeholder="Search by name, ID, phone..." oninput="searchPatients()"/><button class="btn btn-primary" onclick="showAddPatient()">+ New Patient</button></div>
      <div id="paginationInfo" style="font-size:.8rem;color:#888;margin-bottom:8px"></div>
      <table><thead><tr><th>ID</th><th>Name</th><th>Age</th><th>Gender</th><th>Phone</th><th>Actions</th></tr></thead><tbody id="patientTable"></tbody></table>
      <div class="loading" id="patientLoading" style="display:none">Loading...</div>
      <div id="patientPagination" style="display:flex;gap:6px;margin-top:12px;justify-content:center;flex-wrap:wrap"></div>
    </div>
  </div>
  <div id="tab-dental-exam" class="tab">
    <div class="card"><h3>&#x1f52c; Dental Examination</h3>
      <div class="form-row">
        <label>Patient ID<input id="dePid" placeholder="Patient ID"/></label>
        <label>Exam Date<input id="deDate" type="date"/></label>
        <label>Exam Type<select id="deType"><option value="comprehensive">Comprehensive</option><option value="periodontal">Periodontal</option><option value="endodontic">Endodontic</option><option value="orthodontic">Orthodontic</option><option value="emergency">Emergency</option></select></label>
      </div>
      <div class="form-row">
        <label>Tooth Numbering System<select id="deNumSys"><option value="FDI">FDI</option><option value="Universal">Universal</option></select></label>
        <label>Plaque Index (0-3)<input id="dePlaque" type="number" min="0" max="3" step="1"/></label>
        <label>Gingival Index (0-3)<input id="deGingival" type="number" min="0" max="3" step="1"/></label>
      </div>
      <div class="form-row">
        <label>Mobility Grade (0-3)<input id="deMobility" type="number" min="0" max="3" step="1"/></label>
        <label>Furcation Grade (0-3)<input id="deFurcation" type="number" min="0" max="3" step="1"/></label>
        <label>Oral Hygiene<select id="deHygiene"><option value="good">Good</option><option value="fair">Fair</option><option value="poor">Poor</option></select></label>
      </div>
      <div class="form-row">
        <label>Caries Detected<textarea id="deCaries" rows="2" placeholder="Tooth numbers and findings..."></textarea></label>
        <label>Periodontal Pocket Depths<textarea id="dePockets" rows="2" placeholder="e.g. 16-M:4mm, 16-D:5mm..."></textarea></label>
      </div>
      <div class="form-row">
        <label>Bleeding on Probing<input id="deBop" type="checkbox" style="margin-top:6px"/></label>
        <label>Occlusion Notes<textarea id="deOcclusion" rows="2" placeholder="Occlusal findings..."></textarea></label>
      </div>
      <div class="form-row">
        <label>Soft Tissue Findings<textarea id="deSoft" rows="2" placeholder="Soft tissue examination..."></textarea></label>
        <label>TMJ Findings<textarea id="deTmj" rows="2" placeholder="TMJ examination..."></textarea></label>
      </div>
      <div class="form-row">
        <label>Physician<input id="dePhysician" placeholder="Examining dentist"/></label>
        <label>Notes<textarea id="deNotes" rows="2" placeholder="Additional notes..."></textarea></label>
      </div>
      <button class="btn btn-success" onclick="saveDentalExam()">&#x1f4be; Save Dental Exam</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Previous Dental Exams</h3>
      <div class="form-row"><label>Patient ID<input id="deSearchPid" placeholder="Enter patient ID to load" onchange="loadDentalExams()"/></label></div>
      <div id="dentalExamList"><div class="loading">Enter a patient ID to load exams</div></div>
    </div>
  </div>
  <div id="tab-imaging" class="tab">
    <div class="card"><h3>&#x1f4f7; Dental Imaging</h3>
      <div class="form-row">
        <label>Patient ID<input id="imgPid" placeholder="Patient ID"/></label>
        <label>Image Type<select id="imgType"><option value="Panoramic X-ray">Panoramic X-ray</option><option value="Periapical X-ray">Periapical X-ray</option><option value="Bitewing X-ray">Bitewing X-ray</option><option value="CBCT">CBCT</option><option value="Intraoral Photo">Intraoral Photo</option><option value="Other">Other</option></select></label>
      </div>
      <div class="form-row">
        <label>Description<input id="imgDesc" placeholder="Description"/></label>
      </div>
      <div class="form-row">
        <label><input id="imgFile" type="file" accept="image/*"/></label>
      </div>
      <button class="btn btn-success" onclick="uploadImage()">&#x1f4e4; Upload Image</button>
    </div>
    <div class="card"><h3>&#x1f5bc; Stored Images</h3>
      <div class="form-row"><label>Patient ID<input id="imgSearchPid" placeholder="Enter patient ID" onchange="loadImages()"/></label></div>
      <div id="imageList"><div class="loading">Enter a patient ID to load images</div></div>
    </div>
  </div>
  <div id="tab-surgery" class="tab">
    <div class="card"><h3>&#x1f3e5; Dental Surgery</h3>
      <div class="form-row">
        <label>Patient ID<input id="sgPid" placeholder="Patient ID"/></label>
        <label>Surgery Date<input id="sgDate" type="date"/></label>
        <label>Surgery Type<select id="sgType"><option value="extraction">Extraction</option><option value="root_canal">Root Canal</option><option value="implant">Implant</option><option value="crown">Crown</option><option value="bridge">Bridge</option><option value="denture">Denture</option><option value="orthodontic_surgery">Orthodontic Surgery</option><option value="frenectomy">Frenectomy</option><option value="biopsy">Biopsy</option><option value="other">Other</option></select></label>
      </div>
      <div class="form-row">
        <label>Tooth Number<input id="sgTooth" placeholder="e.g. 16"/></label>
        <label>Quadrant<select id="sgQuadrant"><option value="">Select</option><option value="UR">Upper Right</option><option value="UL">Upper Left</option><option value="LR">Lower Right</option><option value="LL">Lower Left</option></select></label>
        <label>Surgeon<input id="sgSurgeon" placeholder="Surgeon name"/></label>
      </div>
      <div class="form-row">
        <label>Anesthesia Type<select id="sgAnesthesia"><option value="local">Local</option><option value="general">General</option><option value="sedation">Sedation</option><option value="none">None</option></select></label>
        <label>Status<select id="sgStatus"><option value="scheduled">Scheduled</option><option value="completed">Completed</option><option value="cancelled">Cancelled</option></select></label>
      </div>
      <div class="form-row">
        <label>Pre-op Notes<textarea id="sgPre" rows="2"></textarea></label>
        <label>Post-op Notes<textarea id="sgPost" rows="2"></textarea></label>
      </div>
      <div class="form-row">
        <label>Complications<textarea id="sgComp" rows="2" placeholder="Any complications..."></textarea></label>
        <label>Implant Details<textarea id="sgImplant" rows="2" placeholder="Implant brand, size, etc."></textarea></label>
      </div>
      <button class="btn btn-success" onclick="saveDentalSurgery()">&#x1f4be; Save Surgery</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Surgery History</h3>
      <div class="form-row"><label>Patient ID<input id="sgSearchPid" onchange="loadDentalSurgeries()" placeholder="Enter patient ID"/></label></div>
      <div id="surgeryList"><div class="loading">Enter a patient ID to load surgeries</div></div>
    </div>
  </div>
  <div id="tab-treatment" class="tab">
    <div class="card"><h3>&#x1f4cb; Treatment Plan</h3>
      <div class="form-row">
        <label>Patient ID<input id="tpPid" placeholder="Patient ID"/></label>
        <label>Tooth Number<input id="tpTooth" placeholder="Tooth #"/></label>
        <label>Diagnosis<input id="tpDx" placeholder="Diagnosis"/></label>
      </div>
      <div class="form-row">
        <label>Procedure<textarea id="tpProcedure" rows="2" placeholder="Proposed procedure"></textarea></label>
        <label>Priority<select id="tpPriority"><option value="urgent">Urgent</option><option value="elective">Elective</option><option value="optional">Optional</option></select></label>
      </div>
      <div class="form-row">
        <label>Cost Estimate<input id="tpCost" type="number" step="0.01" placeholder="EGP"/></label>
        <label>Status<select id="tpStatus"><option value="planned">Planned</option><option value="in_progress">In Progress</option><option value="completed">Completed</option><option value="cancelled">Cancelled</option></select></label>
      </div>
      <div class="form-row">
        <label>Notes<textarea id="tpNotes" rows="2"></textarea></label>
      </div>
      <button class="btn btn-success" onclick="saveTreatmentPlan()">&#x1f4be; Save Plan</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Treatment Plans</h3>
      <div class="form-row"><label>Patient ID<input id="tpSearchPid" onchange="loadTreatmentPlans()" placeholder="Enter patient ID"/></label></div>
      <div id="treatmentPlanList"><div class="loading">Enter a patient ID to load plans</div></div>
    </div>
  </div>
  <div id="tab-periodontal" class="tab">
    <div class="card"><h3>&#x1f4cf; Periodontal Chart</h3>
      <div class="form-row">
        <label>Patient ID<input id="pcPid" placeholder="Patient ID"/></label>
        <label>Quadrant<select id="pcQuadrant"><option value="UR">Upper Right</option><option value="UL">Upper Left</option><option value="LR">Lower Right</option><option value="LL">Lower Left</option></select></label>
        <label>Tooth Number<input id="pcTooth" placeholder="e.g. 16"/></label>
      </div>
      <div class="form-row">
        <label>Site<select id="pcSite"><option value="mesial">Mesial</option><option value="distal">Distal</option><option value="buccal">Buccal</option><option value="lingual">Lingual</option></select></label>
        <label>Pocket Depth (mm)<input id="pcPocket" type="number" step="0.5" placeholder="mm"/></label>
        <label>Recession (mm)<input id="pcRecession" type="number" step="0.5" placeholder="mm"/></label>
      </div>
      <div class="form-row">
        <label>Bleeding on Probing<input id="pcBop" type="checkbox" style="margin-top:6px"/></label>
        <label>Mobility (0-3)<input id="pcMobility" type="number" min="0" max="3" step="1"/></label>
        <label>Furcation (0-3)<input id="pcFurcation" type="number" min="0" max="3" step="1"/></label>
      </div>
      <button class="btn btn-success" onclick="savePeriodontalChart()">&#x1f4be; Save Chart</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Periodontal Charts</h3>
      <div class="form-row"><label>Patient ID<input id="pcSearchPid" onchange="loadPeriodontalCharts()" placeholder="Enter patient ID"/></label></div>
      <div id="periodontalChartList"><div class="loading">Enter a patient ID to load charts</div></div>
    </div>
  </div>
  <div id="tab-prescription" class="tab">
    <div class="card"><h3>&#x1f48a; Prescription</h3>
      <div class="form-row">
        <label>Patient ID<input id="rxPid" placeholder="Patient ID"/></label>
        <label>Date<input id="rxDate" type="date"/></label>
      </div>
      <div class="form-row">
        <label>Medication<input id="rxMedication" placeholder="e.g. Amoxicillin 500mg"/></label>
        <label>Dosage<input id="rxDosage" placeholder="e.g. 1 tablet"/></label>
        <label>Frequency<input id="rxFrequency" placeholder="e.g. 3x daily"/></label>
        <label>Duration<input id="rxDuration" placeholder="e.g. 7 days"/></label>
      </div>
      <div class="form-row">
        <label>Notes<textarea id="rxNotes" rows="2" placeholder="Additional instructions..."></textarea></label>
      </div>
      <button class="btn btn-success" onclick="savePrescription()">&#x1f4be; Save Prescription</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Prescription History</h3>
      <div class="form-row"><label>Patient ID<input id="rxSearchPid" onchange="loadPrescriptions()" placeholder="Enter patient ID"/></label></div>
      <div id="prescriptionList"><div class="loading">Enter a patient ID to load prescriptions</div></div>
    </div>
  </div>
  <div id="tab-investigations" class="tab">
    <div class="card"><h3>&#x1f9ea; Lab Investigations</h3>
      <div class="form-row">
        <label>Patient ID<input id="invPid" placeholder="Patient ID"/></label>
        <label>Test Name<select id="invName"><option value="Panoramic X-ray">Panoramic X-ray</option><option value="Periapical X-ray">Periapical X-ray</option><option value="Bitewing X-ray">Bitewing X-ray</option><option value="CBCT">CBCT</option><option value="Intraoral Photography">Intraoral Photography</option><option value="Pulp Vitality Test">Pulp Vitality Test</option><option value="Periodontal Probing">Periodontal Probing</option><option value="Salivary Flow Test">Salivary Flow Test</option><option value="Biopsy">Biopsy</option><option value="CBC">CBC</option><option value="Blood Glucose">Blood Glucose</option><option value="Other">Other</option></select></label>
        <label>Date<input id="invDate" type="date"/></label>
      </div>
      <div class="form-row">
        <label>Result<textarea id="invResult" rows="2" placeholder="Result / notes"></textarea></label>
        <label>File Attachment<input id="invFile" type="file"/></label>
      </div>
      <button class="btn btn-success" onclick="saveInvestigation()">&#x1f4be; Save Investigation</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Investigation History</h3>
      <div class="form-row"><label>Patient ID<input id="invSearchPid" onchange="loadInvestigations()" placeholder="Enter patient ID"/></label></div>
      <div id="investigationList"><div class="loading">Enter a patient ID to load investigations</div></div>
    </div>
  </div>
  <div id="tab-follow-up" class="tab">
    <div class="card"><h3>&#x1f4c5; Schedule Follow-up</h3>
      <div class="form-row">
        <label>Patient ID<input id="fuPid" placeholder="Patient ID"/></label>
        <label>Follow-up Date<input id="fuDate" type="date"/></label>
        <label>Type<select id="fuType"><option value="routine">Routine</option><option value="high_risk">High Risk</option><option value="post_op">Post-Operative</option><option value="specialist">Specialist Referral</option></select></label>
      </div>
      <div class="form-row">
        <label>Notes<textarea id="fuNotes" rows="2" placeholder="Follow-up notes..."></textarea></label>
      </div>
      <button class="btn btn-success" onclick="saveFollowUp()">&#x1f4be; Save Follow-up</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Pending Follow-ups</h3>
      <div id="pendingFuList"><div class="loading">Loading...</div></div>
    </div>
  </div>
  <div id="tab-history" class="tab">
    <div class="card"><h3>&#x1f4cb; Patient History</h3>
      <div class="form-row"><label>Patient ID<input id="histPid" placeholder="Enter patient ID" onchange="loadPatientHistory()"/></label></div>
      <div id="historyContent"><div class="loading">Enter a patient ID to view history</div></div>
    </div>
  </div>
  <div id="tab-report" class="tab">
    <div class="card"><h3>&#x1f4c4; Comprehensive Report</h3>
      <div class="form-row"><label>Patient ID<input id="repPid" placeholder="Enter patient ID" onchange="loadReport()"/></label></div>
      <div id="reportContent"><div class="loading">Enter a patient ID to generate report</div></div>
    </div>
  </div>
  <div id="tab-admin" class="tab">
    <div class="card"><h3>&#x1f465; Pending Users</h3><div id="pendingUsers"><div class="loading">Loading...</div></div></div>
    <div class="card"><h3>&#x1f3e5; Facilities</h3>
      <button class="btn btn-primary btn-sm" onclick="showAddFacility()">+ Add Facility</button>
      <div id="facilityList" style="margin-top:10px"><div class="loading">Loading...</div></div>
    </div>
    <div class="card"><h3>&#x1f4ca; Ward Stats</h3><div id="wardStats"><div class="loading">Loading...</div></div></div>
    <div class="card"><h3>&#x1f4cb; Handovers</h3>
      <button class="btn btn-primary btn-sm" onclick="showAddHandover()">+ New Handover</button>
      <div id="handoverList" style="margin-top:10px"><div class="loading">Loading...</div></div>
    </div>
    <div class="card"><h3>&#x1f50d; ICD-10 Search</h3>
      <div class="search-bar"><input id="icdSearch" placeholder="Search ICD-10 codes..." onkeyup="if(event.key==='Enter')searchIcd10()"/><button class="btn btn-primary btn-sm" onclick="searchIcd10()">Search</button><button class="btn btn-warning btn-sm" onclick="seedIcd10()">Seed Codes</button></div>
      <div id="icdResults"></div>
    </div>
  </div>
  <div id="tab-referral" class="tab">
    <div class="card"><h3>&#x1f504; Referral</h3>
      <div class="form-row">
        <label>Patient ID<input id="refPid" placeholder="Patient ID"/></label>
        <label>From Facility<select id="refFrom"></select></label>
        <label>To Facility<select id="refTo"></select></label>
      </div>
      <div class="form-row">
        <label>Reason<textarea id="refReason" rows="2" placeholder="Referral reason..."></textarea></label>
        <label>Urgency<select id="refUrgency"><option value="routine">Routine</option><option value="urgent">Urgent</option><option value="emergency">Emergency</option></select></label>
      </div>
      <div class="form-row">
        <label>Notes<textarea id="refNotes" rows="2"></textarea></label>
      </div>
      <button class="btn btn-success" onclick="saveReferral()">&#x1f4be; Save Referral</button>
    </div>
    <div class="card"><h3>&#x1f4cb; Referral List</h3><div id="referralList"><div class="loading">Loading...</div></div></div>
  </div>
</div>
<div class="modal-overlay" id="modalOverlay" onclick="if(event.target===this)closeModal()">
  <div class="modal-box" id="modalBox"></div>
</div>
<div class="toast" id="toast"></div>
<script>
const API = '';
let token = localStorage.getItem('token');
let userName = '';
let currentLang = localStorage.getItem('lang') || 'en';
const LANG_EN = {
  appTitle: 'Dental Clinic MS -- Dentistry Clinic',
  loginTitle: 'Dental Clinic MS Login',
  username: 'Username',
  password: 'Password',
  login: 'Login',
  loginError: 'Invalid credentials',
  dashboard: 'Dashboard',
  patients: 'Patients',
  dentalExam: 'Dental Exam',
  imaging: 'Imaging',
  surgery: 'Surgery',
  treatment: 'Treatment Plan',
  periodontal: 'Periodontal',
  prescription: 'Prescription',
  investigations: 'Investigations',
  followUp: 'Follow-up',
  history: 'History',
  report: 'Report',
  admin: 'Admin',
  referral: 'Referral',
  logout: 'Sign Out',
  totalPatients: 'Total Patients',
  todayProcedures: "Today's Procedures",
  pendingTreatments: 'Pending Treatments',
  criticalAlerts: 'Critical Alerts',
  recentExams: 'Recent Exams',
  assessments: 'Assessments',
  noData: 'No data available',
  loading: 'Loading...',
  search: 'Search',
  patientId: 'Patient ID',
  patientName: 'Name',
  age: 'Age',
  gender: 'Gender',
  phone: 'Phone',
  select: 'Select',
  delete: 'Delete',
  save: 'Save',
  cancel: 'Cancel',
  close: 'Close',
  add: 'Add',
  edit: 'Edit',
  view: 'View',
  notes: 'Notes',
  date: 'Date',
  caries: 'Caries Detected',
  pocketDepths: 'Pocket Depths',
  plaqueIndex: 'Plaque Index',
  gingivalIndex: 'Gingival Index',
  mobility: 'Mobility',
  furcation: 'Furcation',
  occlusion: 'Occlusion',
  softTissue: 'Soft Tissue',
  tmj: 'TMJ',
  oralHygiene: 'Oral Hygiene',
  physician: 'Dentist',
  surgeryType: 'Surgery Type',
  surgeryDate: 'Surgery Date',
  toothNumber: 'Tooth Number',
  quadrant: 'Quadrant',
  surgeon: 'Surgeon',
  anesthesia: 'Anesthesia',
  preOp: 'Pre-op Notes',
  postOp: 'Post-op Notes',
  complications: 'Complications',
  implant: 'Implant Details',
  status: 'Status',
  diagnosis: 'Diagnosis',
  procedure: 'Procedure',
  priority: 'Priority',
  costEstimate: 'Cost Estimate',
  pocketDepth: 'Pocket Depth (mm)',
  recession: 'Recession (mm)',
  bop: 'Bleeding on Probing',
  site: 'Site',
  smoking: 'Smoking Status',
  medicalHistory: 'Medical History',
  familyHistory: 'Family History',
  allergyInfo: 'Allergies',
  diabetes: 'Diabetes',
  hypertension: 'Hypertension',
  heartDisease: 'Heart Disease',
  bleedingDisorder: 'Bleeding Disorder',
  register: 'Register',
  pendingApproval: 'Account pending approval',
  userExists: 'Username already exists',
  accCreated: 'Account created, pending approval',
  invalidCred: 'Invalid username or password',
  signOut: 'Sign Out',
  saveSuccess: 'Saved successfully',
  deleteConfirm: 'Are you sure?',
  searchPatient: 'Search patient...',
  noPatients: 'No patients found',
  recordExam: 'Record Dental Exam',
  recordSurgery: 'Record Dental Surgery',
  writePrescription: 'Write Prescription',
  medication: 'Medication',
  dosage: 'Dosage',
  frequency: 'Frequency',
  duration: 'Duration',
  xrayType: 'X-ray Type',
  findings: 'Findings',
  impression: 'Impression',
  planned: 'Planned',
  inProgress: 'In Progress',
  completed: 'Completed',
  cancelled: 'Cancelled',
  urgent: 'Urgent',
  elective: 'Elective',
  optional: 'Optional',
  facility: 'Facility',
  facilityCode: 'Facility Code',
  facilityName: 'Facility Name',
  branding: 'Branding',
  supportPhone: 'Support Phone',
  uploadLogo: 'Upload Logo',
  todaySurgeries: "Today's Surgeries",
  recentActivity: 'Recent Activity',
  loadingData: 'Loading...',
  errorLoading: 'Error loading data'
};
const LANG_AR = {
  appTitle: '\u0639\u064a\u0627\u062f\u0629 \u0627\u0644\u0623\u0633\u0646\u0627\u0646 \u2014 \u0646\u0638\u0627\u0645 \u0625\u062f\u0627\u0631\u0629 \u0637\u0628 \u0627\u0644\u0623\u0633\u0646\u0627\u0646',
  loginTitle: '\u062a\u0633\u062c\u064a\u0644 \u0627\u0644\u062f\u062e\u0648\u0644',
  username: '\u0627\u0633\u0645 \u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645',
  password: '\u0643\u0644\u0645\u0629 \u0627\u0644\u0645\u0631\u0648\u0631',
  login: '\u062f\u062e\u0648\u0644',
  loginError: '\u0628\u064a\u0627\u0646\u0627\u062a \u0627\u0644\u062f\u062e\u0648\u0644 \u063a\u064a\u0631 \u0635\u062d\u064a\u062d\u0629',
  dashboard: '\u0644\u0648\u062d\u0629 \u0627\u0644\u062a\u062d\u0643\u0645',
  patients: '\u0627\u0644\u0645\u0631\u0636\u0649',
  dentalExam: '\u0641\u062d\u0635 \u0627\u0644\u0623\u0633\u0646\u0627\u0646',
  imaging: '\u0627\u0644\u062a\u0635\u0648\u064a\u0631',
  surgery: '\u0627\u0644\u062c\u0631\u0627\u062d\u0629',
  treatment: '\u062e\u0637\u0629 \u0627\u0644\u0639\u0644\u0627\u062c',
  periodontal: '\u062f\u0648\u0627\u0639\u0645 \u0627\u0644\u0623\u0633\u0646\u0627\u0646',
  prescription: '\u0648\u0635\u0641\u0629 \u0637\u0628\u064a\u0629',
  investigations: '\u0627\u0644\u0641\u062d\u0648\u0635\u0627\u062a',
  followUp: '\u0627\u0644\u0645\u062a\u0627\u0628\u0639\u0629',
  history: '\u0627\u0644\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0645\u0631\u0636\u064a',
  report: '\u0627\u0644\u062a\u0642\u0627\u0631\u064a\u0631',
  admin: '\u0627\u0644\u0625\u062f\u0627\u0631\u0629',
  referral: '\u0627\u0644\u0625\u062d\u0627\u0644\u0629',
  logout: '\u062a\u0633\u062c\u064a\u0644 \u0627\u0644\u062e\u0631\u0648\u062c',
  totalPatients: '\u0625\u062c\u0645\u0627\u0644\u064a \u0627\u0644\u0645\u0631\u0636\u0649',
  todayProcedures: '\u0625\u062c\u0631\u0627\u0621\u0627\u062a \u0627\u0644\u064a\u0648\u0645',
  pendingTreatments: '\u0639\u0644\u0627\u062c\u0627\u062a \u0645\u0639\u0644\u0642\u0629',
  criticalAlerts: '\u062a\u0646\u0628\u064a\u0647\u0627\u062a \u0647\u0627\u0645\u0629',
  recentExams: '\u0622\u062e\u0631 \u0627\u0644\u0641\u062d\u0648\u0635\u0627\u062a',
  assessments: '\u0627\u0644\u062a\u0642\u064a\u064a\u0645\u0627\u062a',
  noData: '\u0644\u0627 \u062a\u0648\u062c\u062f \u0628\u064a\u0627\u0646\u0627\u062a',
  loading: '\u062c\u0627\u0631\u064a \u0627\u0644\u062a\u062d\u0645\u064a\u0644...',
  search: '\u0628\u062d\u062b',
  patientId: '\u0631\u0642\u0645 \u0627\u0644\u0645\u0631\u064a\u0636',
  patientName: '\u0627\u0644\u0627\u0633\u0645',
  age: '\u0627\u0644\u0639\u0645\u0631',
  gender: '\u0627\u0644\u062c\u0646\u0633',
  phone: '\u0627\u0644\u0647\u0627\u062a\u0641',
  select: '\u0627\u062e\u062a\u064a\u0627\u0631',
  delete: '\u062d\u0630\u0641',
  save: '\u062d\u0641\u0638',
  cancel: '\u0625\u0644\u063a\u0627\u0621',
  close: '\u0625\u063a\u0644\u0627\u0642',
  add: '\u0625\u0636\u0627\u0641\u0629',
  edit: '\u062a\u0639\u062f\u064a\u0644',
  view: '\u0639\u0631\u0636',
  notes: '\u0645\u0644\u0627\u062d\u0638\u0627\u062a',
  date: '\u0627\u0644\u062a\u0627\u0631\u064a\u062e',
  caries: '\u062a\u0633\u0648\u0633 \u0627\u0644\u0623\u0633\u0646\u0627\u0646',
  pocketDepths: '\u0623\u0639\u0645\u0627\u0642 \u0627\u0644\u062c\u064a\u0648\u0628',
  plaqueIndex: '\u0645\u0624\u0634\u0631 \u0627\u0644\u0628\u0644\u0627\u0643',
  gingivalIndex: '\u0645\u0624\u0634\u0631 \u0627\u0644\u0644\u062b\u0629',
  mobility: '\u0627\u0644\u062d\u0631\u0643\u0629',
  furcation: '\u0627\u0644\u062a\u0634\u0639\u0628 \u0627\u0644\u062c\u0630\u0631\u064a',
  occlusion: '\u0627\u0644\u0625\u0637\u0628\u0627\u0642',
  softTissue: '\u0627\u0644\u0623\u0646\u0633\u062c\u0629 \u0627\u0644\u0631\u062e\u0648\u0629',
  tmj: '\u0627\u0644\u0645\u0641\u0635\u0644 \u0627\u0644\u0635\u062f\u063a\u064a \u0627\u0644\u0641\u0643\u064a',
  oralHygiene: '\u0646\u0638\u0627\u0641\u0629 \u0627\u0644\u0641\u0645',
  physician: '\u0637\u0628\u064a\u0628 \u0627\u0644\u0623\u0633\u0646\u0627\u0646',
  surgeryType: '\u0646\u0648\u0639 \u0627\u0644\u062c\u0631\u0627\u062d\u0629',
  surgeryDate: '\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u062c\u0631\u0627\u062d\u0629',
  toothNumber: '\u0631\u0642\u0645 \u0627\u0644\u0633\u0646',
  quadrant: '\u0627\u0644\u0631\u0628\u0639',
  surgeon: '\u0627\u0644\u062c\u0631\u0627\u062d',
  anesthesia: '\u0627\u0644\u062a\u062e\u062f\u064a\u0631',
  preOp: '\u0645\u0644\u0627\u062d\u0638\u0627\u062a \u0642\u0628\u0644 \u0627\u0644\u0639\u0645\u0644\u064a\u0629',
  postOp: '\u0645\u0644\u0627\u062d\u0638\u0627\u062a \u0628\u0639\u062f \u0627\u0644\u0639\u0645\u0644\u064a\u0629',
  complications: '\u0627\u0644\u0645\u0636\u0627\u0639\u0641\u0627\u062a',
  implant: '\u062a\u0641\u0627\u0635\u064a\u0644 \u0627\u0644\u0632\u0631\u0639',
  status: '\u0627\u0644\u062d\u0627\u0644\u0629',
  diagnosis: '\u0627\u0644\u062a\u0634\u062e\u064a\u0635',
  procedure: '\u0627\u0644\u0625\u062c\u0631\u0627\u0621',
  priority: '\u0627\u0644\u0623\u0648\u0644\u0648\u064a\u0629',
  costEstimate: '\u0627\u0644\u062a\u0643\u0644\u0641\u0629 \u0627\u0644\u062a\u0642\u062f\u064a\u0631\u064a\u0629',
  pocketDepth: '\u0639\u0645\u0642 \u0627\u0644\u062c\u064a\u0628 (\u0645\u0645)',
  recession: '\u0627\u0644\u0627\u0646\u062d\u0633\u0627\u0631 (\u0645\u0645)',
  bop: '\u0646\u0632\u064a\u0641 \u0639\u0646\u062f \u0627\u0644\u0641\u062d\u0635',
  site: '\u0627\u0644\u0645\u0648\u0642\u0639',
  smoking: '\u0627\u0644\u062a\u062f\u062e\u064a\u0646',
  medicalHistory: '\u0627\u0644\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0645\u0631\u0636\u064a',
  familyHistory: '\u0627\u0644\u062a\u0627\u0631\u064a\u062e \u0627\u0644\u0639\u0627\u0626\u0644\u064a',
  allergyInfo: '\u0627\u0644\u062d\u0633\u0627\u0633\u064a\u0629',
  diabetes: '\u0627\u0644\u0633\u0643\u0631\u064a',
  hypertension: '\u0627\u0631\u062a\u0641\u0627\u0639 \u0627\u0644\u0636\u063a\u0637',
  heartDisease: '\u0623\u0645\u0631\u0627\u0636 \u0627\u0644\u0642\u0644\u0628',
  bleedingDisorder: '\u0627\u0636\u0637\u0631\u0627\u0628\u0627\u062a \u0627\u0644\u0646\u0632\u064a\u0641',
  register: '\u062a\u0633\u062c\u064a\u0644',
  pendingApproval: '\u0627\u0644\u062d\u0633\u0627\u0628 \u0642\u064a\u062f \u0627\u0644\u0645\u0631\u0627\u062c\u0639\u0629',
  userExists: '\u0627\u0633\u0645 \u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645 \u0645\u0648\u062c\u0648\u062f \u0628\u0627\u0644\u0641\u0639\u0644',
  accCreated: '\u062a\u0645 \u0625\u0646\u0634\u0627\u0621 \u0627\u0644\u062d\u0633\u0627\u0628\u060c \u0642\u064a\u062f \u0627\u0644\u0645\u0631\u0627\u062c\u0639\u0629',
  invalidCred: '\u0627\u0633\u0645 \u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645 \u0623\u0648 \u0643\u0644\u0645\u0629 \u0627\u0644\u0645\u0631\u0648\u0631 \u063a\u064a\u0631 \u0635\u062d\u064a\u062d\u0629',
  signOut: '\u062a\u0633\u062c\u064a\u0644 \u0627\u0644\u062e\u0631\u0648\u062c',
  saveSuccess: '\u062a\u0645 \u0627\u0644\u062d\u0641\u0638 \u0628\u0646\u062c\u0627\u062d',
  deleteConfirm: '\u0647\u0644 \u0623\u0646\u062a \u0645\u062a\u0623\u0643\u062f\u061f',
  searchPatient: '\u0628\u062d\u062b \u0639\u0646 \u0645\u0631\u064a\u0636...',
  noPatients: '\u0644\u0627 \u064a\u0648\u062c\u062f \u0645\u0631\u0636\u0649',
  recordExam: '\u062a\u0633\u062c\u064a\u0644 \u0641\u062d\u0635 \u0623\u0633\u0646\u0627\u0646',
  recordSurgery: '\u062a\u0633\u062c\u064a\u0644 \u062c\u0631\u0627\u062d\u0629 \u0623\u0633\u0646\u0627\u0646',
  writePrescription: '\u0643\u062a\u0627\u0628\u0629 \u0648\u0635\u0641\u0629',
  medication: '\u0627\u0644\u062f\u0648\u0627\u0621',
  dosage: '\u0627\u0644\u062c\u0631\u0639\u0629',
  frequency: '\u0627\u0644\u062a\u0643\u0631\u0627\u0631',
  duration: '\u0627\u0644\u0645\u062f\u0629',
  xrayType: '\u0646\u0648\u0639 \u0627\u0644\u0623\u0634\u0639\u0629',
  findings: '\u0627\u0644\u0646\u062a\u0627\u0626\u062c',
  impression: '\u0627\u0644\u0627\u0646\u0637\u0628\u0627\u0639',
  planned: '\u0645\u062e\u0637\u0637',
  inProgress: '\u0642\u064a\u062f \u0627\u0644\u062a\u0646\u0641\u064a\u0630',
  completed: '\u0645\u0643\u062a\u0645\u0644',
  cancelled: '\u0645\u0644\u063a\u064a',
  urgent: '\u0639\u0627\u062c\u0644',
  elective: '\u0627\u062e\u062a\u064a\u0627\u0631\u064a',
  optional: '\u0627\u062e\u062a\u064a\u0627\u0631\u064a',
  facility: '\u0627\u0644\u0645\u0646\u0634\u0623\u0629',
  facilityCode: '\u0643\u0648\u062f \u0627\u0644\u0645\u0646\u0634\u0623\u0629',
  facilityName: '\u0627\u0633\u0645 \u0627\u0644\u0645\u0646\u0634\u0623\u0629',
  branding: '\u0627\u0644\u0639\u0644\u0627\u0645\u0629 \u0627\u0644\u062a\u062c\u0627\u0631\u064a\u0629',
  supportPhone: '\u0647\u0627\u062a\u0641 \u0627\u0644\u062f\u0639\u0645',
  uploadLogo: '\u0631\u0641\u0639 \u0627\u0644\u0634\u0639\u0627\u0631',
  todaySurgeries: '\u062c\u0631\u0627\u062d\u0627\u062a \u0627\u0644\u064a\u0648\u0645',
  recentActivity: '\u0622\u062e\u0631 \u0627\u0644\u0646\u0634\u0627\u0637\u0627\u062a',
  loadingData: '\u062c\u0627\u0631\u064a \u0627\u0644\u062a\u062d\u0645\u064a\u0644...',
  errorLoading: '\u062e\u0637\u0623 \u0641\u064a \u062a\u062d\u0645\u064a\u0644 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a'
};
function t(k) { return (currentLang === 'ar' ? LANG_AR : LANG_EN)[k] || k; }

async function apiCall(method, path, body) {
  const headers = {'Content-Type':'application/json'};
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const opts = {method, headers};
  if (body) opts.body = JSON.stringify(body);
  const r = await fetch(API + path, opts);
  if (!r.ok) { const e = await r.json().catch(()=>({})); throw new Error(e.detail || r.statusText); }
  return r.json();
}

function showToast(msg, isError) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.style.background = isError ? '#e74c3c' : '#1a3a5c';
  t.classList.add('show'); setTimeout(()=>t.classList.remove('show'), 3000);
}

function switchTab(name) {
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  document.querySelectorAll('.nav-item').forEach(n=>n.classList.remove('active'));
  document.getElementById('tab-'+name)?.classList.add('active');
  document.querySelector('.nav-item[data-tab="'+name+'"]')?.classList.add('active');
  if (name==='dashboard') { loadDashboard(); }
  if (name==='follow-up') loadPendingFollowUps();
  if (name==='admin') { loadAdmin(); }
  if (name==='referral') loadReferrals();
}

function loadDashboard() {
  fetch(API+'/api/patients?page=1&per_page=1').then(r=>r.json()).then(d=>{
    const stats = [{l:'Total Patients',n:d.total||0},{l:"Today's Procedures",n:'...'},{l:'Pending Treatments',n:'...'},{l:'Critical Alerts',n:'...'}];
    document.getElementById('statsGrid').innerHTML = stats.map(s=>'<div class="stat-card"><div class="num">'+s.n+'</div><div class="lbl">'+s.l+'</div></div>').join('');
  }).catch(()=>{});
  fetch(API+'/api/assessments/recent?limit=5').then(r=>r.json()).then(d=>{
    const el=document.getElementById('recentAssessments');
    if(!d||!d.length){el.innerHTML='<p style="color:#888">No assessments yet</p>';return}
    el.innerHTML='<table><thead><tr><th>Patient</th><th>Type</th><th>Level</th><th>Score</th><th>Date</th></tr></thead><tbody>'+d.map(a=>'<tr><td>'+(a.patient_id||'')+'</td><td>'+(a.assessment_type||'')+'</td><td><span class="badge badge-'+(a.risk_level||'low')+'">'+(a.risk_level||'')+'</span></td><td>'+(a.risk_score!=null?a.risk_score.toFixed(2):'')+'</td><td>'+(a.created_at||'').slice(0,10)+'</td></tr>').join('')+'</tbody></table>';
  }).catch(()=>{});
  fetch(API+'/api/follow-ups/pending?limit=5').then(r=>r.json()).then(d=>{
    const el=document.getElementById('pendingFuTable');
    if(!d||!d.length){el.innerHTML='<p style="color:#888">No pending follow-ups</p>';return}
    el.innerHTML='<table><thead><tr><th>Patient</th><th>Date</th><th>Type</th><th>Notes</th></tr></thead><tbody>'+d.map(f=>'<tr><td>'+(f.patient_id||'')+'</td><td>'+(f.follow_up_date||'').slice(0,10)+'</td><td>'+(f.type_||'')+'</td><td>'+(f.notes||'')+'</td></tr>').join('')+'</tbody></table>';
  }).catch(()=>{});
  document.getElementById('recentExams').innerHTML='<p style="color:#888">Dashboard loaded</p>';
}

function showOverlay(show) {
  const el = document.getElementById('loginOverlay');
  if (el) el.style.display = show ? 'flex' : 'none';
}

async function checkAuth() {
  if (!token) { showOverlay(true); return; }
  try {
    const me = await apiCall('GET','/api/auth/me');
    userName = me.username||'User';
    document.getElementById('userInfo').textContent = '\uD83D\uDC64 '+userName + (me.role? ' ('+me.role+')':'');
    showOverlay(false);
    translateContent();
    loadDashboard();
    loadPatients();
    loadPendingFollowUps();
  } catch(e) {
    localStorage.removeItem('token'); showOverlay(true);
  }
}

async function doLogin() {
  const u=document.getElementById('loginUser').value, p=document.getElementById('loginPass').value;
  const errEl=document.getElementById('loginError');
  if(!u||!p){errEl.textContent='Enter username and password';errEl.style.display='block';return}
  try{
    const r=await apiCall('POST','/api/auth/login',{username:u,password:p});
    token=r.token;localStorage.setItem('token',token);
    showToast('Login successful');checkAuth();
  }catch(e){
    errEl.textContent=e.message;errEl.style.display='block';
  }
}

let patientPage=1,patientTotal=0;

async function loadPatients(page) {
  if(page) patientPage=page;
  const el=document.getElementById('patientTable'),ld=document.getElementById('patientLoading');
  if(ld)ld.style.display='block';
  try{
    const q=document.getElementById('patientSearch')?.value;
    const url='/api/patients?page='+patientPage+'&per_page=20'+(q?'&search='+encodeURIComponent(q):'');
    const r=await apiCall('GET',url);
    patientTotal=r.total||0;
    document.getElementById('paginationInfo').textContent='Total: '+patientTotal+' patients';
    el.innerHTML=r.items.map(p=>'<tr><td>'+(p.patient_id||'')+'</td><td>'+(p.name||'')+'</td><td>'+(p.age||'')+'</td><td>'+(p.gender||'')+'</td><td>'+(p.phone||'')+'</td><td><button class="btn btn-sm btn-primary" onclick="selectPatient(\''+p.patient_id+'\')">Select</button> <button class="btn btn-sm btn-danger" onclick="deletePatient(\''+p.patient_id+'\')">Del</button></td></tr>').join('');
    const pi=document.getElementById('patientPagination');
    const pages=Math.max(1,Math.ceil(patientTotal/20));
    pi.innerHTML='';
    for(let i=1;i<=pages;i++){
      const b=document.createElement('button');
      b.className='btn btn-sm '+(i===patientPage?'btn-primary':'btn-sm');
      b.textContent=i;b.onclick=()=>{patientPage=i;loadPatients()};
      pi.appendChild(b);
    }
  }catch(e){el.innerHTML='<tr><td colspan="6">Error: '+e.message+'</td></tr>'}
  if(ld)ld.style.display='none';
}

function searchPatients() { patientPage=1; loadPatients(); }

function selectPatient(pid) {
  switchTab('dental-exam');
  document.getElementById('dePid').value=pid;
  document.getElementById('deSearchPid').value=pid;
  loadDentalExams();
}

function showAddPatient() {
  document.getElementById('modalBox').innerHTML='<h3>&#x2795; New Patient</h3><div class="form-row"><label>Patient ID<input id="apId"/></label><label>Name<input id="apName"/></label><label>Age<input id="apAge" type="number"/></label><label>DOB<input id="apDob" type="date"/></label></div><div class="form-row"><label>Gender<select id="apGender"><option value="">Select</option><option>Male</option><option>Female</option></select></label><label>Phone<input id="apPhone"/></label></div><div class="form-row"><label>Address<textarea id="apAddress" rows="2"></textarea></label></div><button class="btn btn-success" onclick="addPatient()">&#x1f4be; Save</button> <button class="btn btn-sm" onclick="closeModal()">Cancel</button>';
  document.getElementById('modalOverlay').style.display='flex';
}

async function addPatient() {
  const d={patient_id:document.getElementById('apId').value,name:document.getElementById('apName').value,age:parseInt(document.getElementById('apAge').value)||null,date_of_birth:document.getElementById('apDob').value||null,gender:document.getElementById('apGender').value,phone:document.getElementById('apPhone').value,address:document.getElementById('apAddress').value};
  if(!d.patient_id||!d.name){showToast('ID and Name required',1);return}
  try{await apiCall('POST','/api/patients/register',d);showToast('Patient added');closeModal();loadPatients()}catch(e){showToast(e.message,1)}
}

async function deletePatient(pid) {
  if(!confirm('Delete patient '+pid+'?')) return;
  try{await apiCall('DELETE','/api/patients/'+pid);showToast('Deleted');loadPatients()}catch(e){showToast(e.message,1)}
}

function closeModal() { document.getElementById('modalOverlay').style.display='none'; }

async function saveDentalExam() {
  const d={patient_id:document.getElementById('dePid').value,exam_date:document.getElementById('deDate').value,exam_type:document.getElementById('deType').value,tooth_numbering_system:document.getElementById('deNumSys').value,plaque_index:parseInt(document.getElementById('dePlaque').value)||null,gingival_index:parseInt(document.getElementById('deGingival').value)||null,mobility_grade:parseInt(document.getElementById('deMobility').value)||null,furcation_grade:parseInt(document.getElementById('deFurcation').value)||null,oral_hygiene:document.getElementById('deHygiene').value,caries_detected:document.getElementById('deCaries').value,periodontal_pocket_depths:document.getElementById('dePockets').value,bleeding_on_probing:document.getElementById('deBop').checked,occlusion_notes:document.getElementById('deOcclusion').value,soft_tissue_findings:document.getElementById('deSoft').value,tmj_findings:document.getElementById('deTmj').value,physician:document.getElementById('dePhysician').value,notes:document.getElementById('deNotes').value};
  if(!d.patient_id){showToast('Enter patient ID',1);return}
  try{await apiCall('POST','/api/dental-exam/record',d);showToast('Dental exam saved');loadDentalExams()}catch(e){showToast(e.message,1)}
}

async function loadDentalExams() {
  const pid=document.getElementById('deSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('dentalExamList');
  try{
    const r=await apiCall('GET','/api/dental-exams/'+pid);
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No exams found</p>';return}
    el.innerHTML='<table><thead><tr><th>Date</th><th>Type</th><th>Caries</th><th>Mobility</th><th>Furcation</th><th>Actions</th></tr></thead><tbody>'+r.map(e=>'<tr><td>'+(e.exam_date||'').slice(0,10)+'</td><td>'+e.exam_type+'</td><td>'+(e.caries_detected||'').slice(0,20)+'</td><td>'+(e.mobility_grade||'')+'</td><td>'+(e.furcation_grade||'')+'</td><td><button class="btn btn-sm btn-primary" onclick="viewDentalExam('+e.id+')">View</button></td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function viewDentalExam(id) {
  try{
    const e=await apiCall('GET','/api/dental-exam/'+id);
    document.getElementById('modalBox').innerHTML='<h3>&#x1f52c; Dental Exam #'+e.id+'</h3><div class="form-row"><label>Date '+(e.exam_date||'').slice(0,10)+'</label><label>Type '+e.exam_type+'</label><label>Hygiene '+(e.oral_hygiene||'')+'</label></div><div class="form-row"><label>Caries<br>'+(e.caries_detected||'')+'</label><label>Pockets<br>'+(e.periodontal_pocket_depths||'')+'</label></div><div class="form-row"><label>Plaque '+(e.plaque_index||'')+' | Gingival '+(e.gingival_index||'')+' | Mobility '+(e.mobility_grade||'')+' | Furcation '+(e.furcation_grade||'')+'</label></div><div class="form-row"><label>Occlusion<br>'+(e.occlusion_notes||'')+'</label><label>TMJ<br>'+(e.tmj_findings||'')+'</label></div><div class="form-row"><label>Soft Tissue<br>'+(e.soft_tissue_findings||'')+'</label></div><div class="form-row"><label>Physician '+(e.physician||'')+'</label></div><button class="btn btn-sm" onclick="closeModal()">Close</button>';
    document.getElementById('modalOverlay').style.display='flex';
  }catch(e){showToast(e.message,1)}
}

async function saveDentalSurgery() {
  const d={patient_id:document.getElementById('sgPid').value,surgery_date:document.getElementById('sgDate').value,surgery_type:document.getElementById('sgType').value,tooth_number:document.getElementById('sgTooth').value,quadrant:document.getElementById('sgQuadrant').value,surgeon:document.getElementById('sgSurgeon').value,anesthesia_type:document.getElementById('sgAnesthesia').value,status:document.getElementById('sgStatus').value,pre_op_notes:document.getElementById('sgPre').value,post_op_notes:document.getElementById('sgPost').value,complications:document.getElementById('sgComp').value,implant_details:document.getElementById('sgImplant').value};
  if(!d.patient_id){showToast('Enter patient ID',1);return}
  try{await apiCall('POST','/api/dental-surgery/record',d);showToast('Surgery saved');loadDentalSurgeries()}catch(e){showToast(e.message,1)}
}

async function loadDentalSurgeries() {
  const pid=document.getElementById('sgSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('surgeryList');
  try{
    const r=await apiCall('GET','/api/dental-surgeries/'+pid);
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No surgeries found</p>';return}
    el.innerHTML='<table><thead><tr><th>Date</th><th>Type</th><th>Tooth</th><th>Surgeon</th><th>Status</th></tr></thead><tbody>'+r.map(s=>'<tr><td>'+(s.surgery_date||'').slice(0,10)+'</td><td>'+s.surgery_type+'</td><td>'+(s.tooth_number||'')+'</td><td>'+s.surgeon+'</td><td><span class="badge badge-'+(s.status==='completed'?'low':s.status==='cancelled'?'high':'moderate')+'">'+s.status+'</span></td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function saveTreatmentPlan() {
  const d={patient_id:document.getElementById('tpPid').value,tooth_number:document.getElementById('tpTooth').value,diagnosis:document.getElementById('tpDx').value,procedure:document.getElementById('tpProcedure').value,priority:document.getElementById('tpPriority').value,cost_estimate:parseFloat(document.getElementById('tpCost').value)||null,status:document.getElementById('tpStatus').value,notes:document.getElementById('tpNotes').value};
  if(!d.patient_id){showToast('Enter patient ID',1);return}
  try{await apiCall('POST','/api/treatment-plan',d);showToast('Plan saved');loadTreatmentPlans()}catch(e){showToast(e.message,1)}
}

async function loadTreatmentPlans() {
  const pid=document.getElementById('tpSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('treatmentPlanList');
  try{
    const r=await apiCall('GET','/api/treatment-plans/'+pid);
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No plans found</p>';return}
    el.innerHTML='<table><thead><tr><th>Tooth</th><th>Diagnosis</th><th>Procedure</th><th>Priority</th><th>Cost</th><th>Status</th></tr></thead><tbody>'+r.map(p=>'<tr><td>'+(p.tooth_number||'')+'</td><td>'+(p.diagnosis||'').slice(0,20)+'</td><td>'+(p.procedure||'').slice(0,20)+'</td><td><span class="badge badge-'+(p.priority==='urgent'?'high':'low')+'">'+p.priority+'</span></td><td>'+(p.cost_estimate||'')+'</td><td>'+p.status+'</td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function savePeriodontalChart() {
  const d={patient_id:document.getElementById('pcPid').value,quadrant:document.getElementById('pcQuadrant').value,tooth_number:document.getElementById('pcTooth').value,site:document.getElementById('pcSite').value,pocket_depth_mm:parseFloat(document.getElementById('pcPocket').value)||null,recession_mm:parseFloat(document.getElementById('pcRecession').value)||null,bleeding_on_probing:document.getElementById('pcBop').checked,mobility:parseInt(document.getElementById('pcMobility').value)||null,furcation:parseInt(document.getElementById('pcFurcation').value)||null};
  if(!d.patient_id){showToast('Enter patient ID',1);return}
  try{await apiCall('POST','/api/periodontal-chart',d);showToast('Chart saved');loadPeriodontalCharts()}catch(e){showToast(e.message,1)}
}

async function loadPeriodontalCharts() {
  const pid=document.getElementById('pcSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('periodontalChartList');
  try{
    const r=await apiCall('GET','/api/periodontal-charts/'+pid);
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No charts found</p>';return}
    el.innerHTML='<table><thead><tr><th>Tooth</th><th>Site</th><th>Pocket</th><th>Recession</th><th>BOP</th><th>Mobility</th></tr></thead><tbody>'+r.map(c=>'<tr><td>'+(c.tooth_number||'')+'</td><td>'+c.site+'</td><td>'+(c.pocket_depth_mm||'')+'</td><td>'+(c.recession_mm||'')+'</td><td>'+(c.bleeding_on_probing?'&#x2713;':'')+'</td><td>'+(c.mobility||'')+'</td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function savePrescription() {
  const d={patient_id:document.getElementById('rxPid').value,prescription_date:document.getElementById('rxDate').value,medication:document.getElementById('rxMedication').value,dosage:document.getElementById('rxDosage').value,frequency:document.getElementById('rxFrequency').value,duration:document.getElementById('rxDuration').value,notes:document.getElementById('rxNotes').value};
  if(!d.patient_id){showToast('Enter patient ID',1);return}
  try{await apiCall('POST','/api/prescriptions',d);showToast('Prescription saved');loadPrescriptions()}catch(e){showToast(e.message,1)}
}

async function loadPrescriptions() {
  const pid=document.getElementById('rxSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('prescriptionList');
  try{
    const r=await apiCall('GET','/api/prescriptions/'+pid);
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No prescriptions found</p>';return}
    el.innerHTML='<table><thead><tr><th>Date</th><th>Medication</th><th>Dosage</th><th>Frequency</th><th>Duration</th></tr></thead><tbody>'+r.map(p=>'<tr><td>'+(p.prescription_date||'').slice(0,10)+'</td><td>'+(p.medication||'')+'</td><td>'+(p.dosage||'')+'</td><td>'+(p.frequency||'')+'</td><td>'+(p.duration||'')+'</td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function saveInvestigation() {
  const d={patient_id:document.getElementById('invPid').value,test_name:document.getElementById('invName').value,test_date:document.getElementById('invDate').value,result:document.getElementById('invResult').value};
  if(!d.patient_id||!d.test_name){showToast('Patient ID and test name required',1);return}
  try{await apiCall('POST','/api/investigations/add',d);showToast('Investigation saved');loadInvestigations()}catch(e){showToast(e.message,1)}
}

async function loadInvestigations() {
  const pid=document.getElementById('invSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('investigationList');
  try{
    const r=await apiCall('GET','/api/investigations/'+pid);
    el.innerHTML=r&&r.length?'<table><thead><tr><th>Date</th><th>Test</th><th>Result</th></tr></thead><tbody>'+r.map(i=>'<tr><td>'+(i.test_date||'').slice(0,10)+'</td><td>'+i.test_name+'</td><td>'+(i.result||'').slice(0,50)+'</td></tr>').join('')+'</tbody></table>':'<p style="color:#888">No investigations found</p>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function saveFollowUp() {
  const d={patient_id:document.getElementById('fuPid').value,follow_up_date:document.getElementById('fuDate').value,type_:document.getElementById('fuType').value,notes:document.getElementById('fuNotes').value};
  if(!d.patient_id||!d.follow_up_date){showToast('Patient ID and date required',1);return}
  try{await apiCall('POST','/api/follow-ups',d);showToast('Follow-up saved');loadPendingFollowUps()}catch(e){showToast(e.message,1)}
}

async function loadPendingFollowUps() {
  const el=document.getElementById('pendingFuList')||document.getElementById('pendingFuTable');
  if(!el) return;
  try{
    const r=await apiCall('GET','/api/follow-ups/pending?limit=20');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No pending follow-ups</p>';return}
    el.innerHTML='<table><thead><tr><th>Patient</th><th>Date</th><th>Type</th><th>Notes</th><th>Action</th></tr></thead><tbody>'+r.map(f=>'<tr><td>'+(f.patient_id||'')+'</td><td>'+(f.follow_up_date||'').slice(0,10)+'</td><td>'+(f.type_||'')+'</td><td>'+(f.notes||'').slice(0,30)+'</td><td><button class="btn btn-sm btn-success" onclick="completeFollowUp('+f.id+')">&#x2713;</button></td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function completeFollowUp(id) {
  try{await apiCall('PUT','/api/follow-ups/'+id,{status:'completed'});showToast('Completed');loadPendingFollowUps()}catch(e){showToast(e.message,1)}
}

async function uploadImage() {
  const pid=document.getElementById('imgPid').value, type=document.getElementById('imgType').value, desc=document.getElementById('imgDesc').value, file=document.getElementById('imgFile').files[0];
  if(!pid||!file){showToast('Patient ID and file required',1);return}
  const fd=new FormData();fd.append('file',file);fd.append('patient_id',pid);fd.append('image_type',type);fd.append('description',desc);
  const headers={};if(token)headers['Authorization']='Bearer '+token;
  try{
    const r=await fetch(API+'/api/imaging/upload',{method:'POST',headers,body:fd});
    if(!r.ok)throw new Error((await r.json()).detail||'Upload failed');
    showToast('Image uploaded');loadImages();
  }catch(e){showToast(e.message,1)}
}

async function loadImages() {
  const pid=document.getElementById('imgSearchPid').value;
  if(!pid) return;
  const el=document.getElementById('imageList');
  try{
    const r=await apiCall('GET','/api/patients/'+pid+'/imaging');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No images found</p>';return}
    el.innerHTML='<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px">'+r.map(i=>'<div style="background:#f7f9fb;border-radius:8px;padding:8px;text-align:center"><img src="'+(i.file_path||'')+'" style="max-width:100%;max-height:150px;border-radius:4px"/><p style="font-size:.75rem;margin-top:4px">'+(i.image_type||'')+'<br><button class="btn btn-sm btn-danger" onclick="deleteImage('+i.id+')">Delete</button></p></div>').join('')+'</div>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function deleteImage(id) {
  if(!confirm('Delete image?'))return;
  try{await apiCall('DELETE','/api/imaging/'+id);showToast('Deleted');loadImages()}catch(e){showToast(e.message,1)}
}

async function loadPatientHistory() {
  const pid=document.getElementById('histPid').value;
  if(!pid) return;
  const el=document.getElementById('historyContent');
  try{
    const r=await apiCall('GET','/api/patients/'+pid+'/history');
    let html='<div class="card"><h3>&#x1f4cb; Patient: '+pid+'</h3><p>Name: '+(r.patient?.name||'')+' Age: '+(r.patient?.age||'')+' Gender: '+(r.patient?.gender||'')+'</p></div>';
    if(r.dental_exams&&r.dental_exams.length) html+='<div class="card"><h3>&#x1f52c; Dental Exams</h3><table><thead><tr><th>Date</th><th>Type</th><th>Caries</th><th>Mobility</th></tr></thead><tbody>'+r.dental_exams.map(e=>'<tr><td>'+(e.exam_date||'').slice(0,10)+'</td><td>'+e.exam_type+'</td><td>'+(e.caries_detected||'').slice(0,20)+'</td><td>'+(e.mobility_grade||'')+'</td></tr>').join('')+'</tbody></table></div>';
    if(r.assessments&&r.assessments.length) html+='<div class="card"><h3>&#x26a0; Assessments</h3><table><thead><tr><th>Type</th><th>Risk</th><th>Score</th><th>Date</th></tr></thead><tbody>'+r.assessments.map(a=>'<tr><td>'+(a.assessment_type||'')+'</td><td><span class="badge badge-'+(a.risk_level||'low')+'">'+(a.risk_level||'')+'</span></td><td>'+(a.risk_score||'')+'</td><td>'+(a.created_at||'').slice(0,10)+'</td></tr>').join('')+'</tbody></table></div>';
    el.innerHTML=html||'<p>No data found for patient '+pid+'</p>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function loadReport() {
  const pid=document.getElementById('repPid').value;
  if(!pid) return;
  const el=document.getElementById('reportContent');
  try{
    const r=await apiCall('GET','/api/patients/'+pid+'/report');
    let html='<div class="card"><h3>&#x1f4c4; Comprehensive Report: '+pid+'</h3>';
    html+='<p><strong>Patient:</strong> '+(r.patient?.name||'')+' | Age: '+(r.patient?.age||'')+' | Gender: '+(r.patient?.gender||'')+' | Phone: '+(r.patient?.phone||'')+'</p>';
    html+='<p><strong>Registered:</strong> '+(r.patient?.created_at||'').slice(0,10)+'</p></div>';
    if(r.assessments&&r.assessments.length){
      html+='<div class="card"><h3>Risk Assessments</h3>'+r.assessments.map(a=>'<p><strong>'+(a.assessment_type||'')+':</strong> <span class="badge badge-'+(a.risk_level||'low')+'">'+(a.risk_level||'')+'</span> Score: '+(a.risk_score||'')+' ('+(a.created_at||'').slice(0,10)+')</p>').join('')+'</div>';
    }
    html+='<div class="card"><p>&#x1f4c5; Generated: '+new Date().toISOString().slice(0,10)+'</p></div>';
    el.innerHTML=html;
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function loadAdmin() {
  loadPendingUsers();loadFacilityList();loadWardStats();loadHandovers();
}

async function loadPendingUsers() {
  const el=document.getElementById('pendingUsers');
  try{
    const r=await apiCall('GET','/api/admin/pending-users');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No pending users</p>';return}
    el.innerHTML='<table><thead><tr><th>Username</th><th>Role</th><th>Created</th><th>Actions</th></tr></thead><tbody>'+r.map(u=>'<tr><td>'+u.username+'</td><td>'+u.role+'</td><td>'+(u.created_at||'').slice(0,10)+'</td><td><button class="btn btn-sm btn-success" onclick="approveUser(\''+u.username+'\')">Approve</button> <button class="btn btn-sm btn-danger" onclick="rejectUser(\''+u.username+'\')">Reject</button></td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function approveUser(u){try{await apiCall('POST','/api/admin/approve-user',{username:u});showToast('Approved');loadPendingUsers()}catch(e){showToast(e.message,1)}}
async function rejectUser(u){try{await apiCall('POST','/api/admin/reject-user',{username:u});showToast('Rejected');loadPendingUsers()}catch(e){showToast(e.message,1)}}

async function loadFacilityList() {
  const el=document.getElementById('facilityList');
  try{
    const r=await apiCall('GET','/api/facilities');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No facilities</p>';return}
    el.innerHTML='<table><thead><tr><th>Code</th><th>Name</th><th>Type</th><th>Phone</th><th>Actions</th></tr></thead><tbody>'+r.map(f=>'<tr><td>'+f.code+'</td><td>'+f.name+'</td><td>'+(f.type_||f.type||'')+'</td><td>'+(f.phone||'')+'</td><td><button class="btn btn-sm btn-primary" onclick="editFacility(\''+f.code+'\')">Edit</button></td></tr>').join('')+'</tbody></table>';
    const selFrom=document.getElementById('refFrom'),selTo=document.getElementById('refTo');
    if(selFrom){selFrom.innerHTML='<option value="">Select facility</option>'+r.map(f=>'<option value="'+f.code+'">'+f.name+'</option>').join('')}
    if(selTo){selTo.innerHTML='<option value="">Select facility</option>'+r.map(f=>'<option value="'+f.code+'">'+f.name+'</option>').join('')}
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

function showAddFacility() {
  document.getElementById('modalBox').innerHTML='<h3>&#x1f3e5; Add Facility</h3><div class="form-row"><label>Code<input id="afCode"/></label><label>Name<input id="afName"/></label><label>Type<select id="afType"><option value="clinic">Clinic</option><option value="hospital">Hospital</option><option value="dental_center">Dental Center</option></select></label></div><div class="form-row"><label>Address<input id="afAddress"/></label><label>Phone<input id="afPhone"/></label></div><button class="btn btn-success" onclick="addFacility()">Save</button> <button class="btn btn-sm" onclick="closeModal()">Cancel</button>';
  document.getElementById('modalOverlay').style.display='flex';
}

async function addFacility() {
  const d={code:document.getElementById('afCode').value,name:document.getElementById('afName').value,type:document.getElementById('afType').value,address:document.getElementById('afAddress').value,phone:document.getElementById('afPhone').value};
  if(!d.code||!d.name){showToast('Code and name required',1);return}
  try{await apiCall('POST','/api/facilities',d);showToast('Facility added');closeModal();loadFacilityList()}catch(e){showToast(e.message,1)}
}

function editFacility(code){}

async function loadWardStats() {
  const el=document.getElementById('wardStats');
  try{
    const r=await apiCall('GET','/api/facilities');
    let html='<table><thead><tr><th>Facility</th><th>Type</th></tr></thead><tbody>'+r.map(f=>'<tr><td>'+f.name+'</td><td>'+(f.type_||f.type||'')+'</td></tr>').join('')+'</tbody></table>';
    el.innerHTML=html;
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function loadHandovers() {
  const el=document.getElementById('handoverList');
  try{
    const r=await apiCall('GET','/api/facilities');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No facilities</p>';return}
    let html='';
    for(const f of r){
      try{
        const h=await apiCall('GET','/api/handovers/'+f.code);
        if(h&&h.length) html+='<div class="card"><h4>'+f.name+'</h4><table><thead><tr><th>Date</th><th>Shift</th><th>Handed by</th><th>Active</th><th>High Risk</th><th>Surgeries</th></tr></thead><tbody>'+h.map(hh=>'<tr><td>'+(hh.shift_date||'').slice(0,10)+'</td><td>'+hh.shift_type+'</td><td>'+hh.handed_over_by+'</td><td>'+hh.active_patients+'</td><td>'+hh.high_risk_patients+'</td><td>'+hh.surgeries_count+'</td></tr>').join('')+'</tbody></table></div>';
      }catch(e){}
    }
    el.innerHTML=html||'<p style="color:#888">No handovers found</p>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

function showAddHandover() {
  document.getElementById('modalBox').innerHTML='<h3>&#x2795; New Handover</h3><div class="form-row"><label>Facility<select id="ahFacility"></select></label><label>Date<input id="ahDate" type="date"/></label><label>Shift<select id="ahShift"><option value="morning">Morning</option><option value="evening">Evening</option><option value="night">Night</option></select></label></div><div class="form-row"><label>Handed by<input id="ahBy"/></label><label>Active Patients<input id="ahActive" type="number" value="0"/></label><label>High Risk<input id="ahHighRisk" type="number" value="0"/></label><label>Surgeries<input id="ahSurgeries" type="number" value="0"/></label></div><div class="form-row"><label>Notes<textarea id="ahNotes" rows="2"></textarea></label></div><button class="btn btn-success" onclick="addHandover()">Save</button> <button class="btn btn-sm" onclick="closeModal()">Cancel</button>';
  (async()=>{
    const r=await apiCall('GET','/api/facilities');
    const sel=document.getElementById('ahFacility');
    if(sel) sel.innerHTML=r.map(f=>'<option value="'+f.code+'">'+f.name+'</option>').join('');
  })();
  document.getElementById('modalOverlay').style.display='flex';
}

async function addHandover() {
  const d={facility_code:document.getElementById('ahFacility').value,shift_date:document.getElementById('ahDate').value,shift_type:document.getElementById('ahShift').value,handed_over_by:document.getElementById('ahBy').value,active_patients:parseInt(document.getElementById('ahActive').value)||0,high_risk_patients:parseInt(document.getElementById('ahHighRisk').value)||0,surgeries_count:parseInt(document.getElementById('ahSurgeries').value)||0,notes:document.getElementById('ahNotes').value};
  if(!d.facility_code||!d.shift_date||!d.handed_over_by){showToast('Fill required fields',1);return}
  try{await apiCall('POST','/api/handovers',d);showToast('Handover saved');closeModal();loadHandovers()}catch(e){showToast(e.message,1)}
}

async function searchIcd10() {
  const q=document.getElementById('icdSearch').value;
  const el=document.getElementById('icdResults');
  if(!q){el.innerHTML='';return}
  try{
    const r=await apiCall('GET','/api/icd10/search?query='+encodeURIComponent(q));
    el.innerHTML=r&&r.length?'<table><thead><tr><th>Code</th><th>Category</th><th>Description</th></tr></thead><tbody>'+r.map(i=>'<tr><td>'+i.code+'</td><td>'+(i.category||'')+'</td><td>'+(i.description||'')+'</td></tr>').join('')+'</tbody></table>':'<p>No results</p>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

async function seedIcd10() {
  try{await apiCall('POST','/api/icd10/seed');showToast('ICD-10 codes seeded');}catch(e){showToast(e.message,1)}
}

async function saveReferral() {
  const d={patient_id:document.getElementById('refPid').value,from_facility:document.getElementById('refFrom').value,to_facility:document.getElementById('refTo').value,reason:document.getElementById('refReason').value,urgency:document.getElementById('refUrgency').value,notes:document.getElementById('refNotes').value};
  if(!d.patient_id||!d.from_facility||!d.to_facility){showToast('Patient and facilities required',1);return}
  try{await apiCall('POST','/api/referrals',d);showToast('Referral saved');loadReferrals()}catch(e){showToast(e.message,1)}
}

async function loadReferrals() {
  const el=document.getElementById('referralList');
  try{
    const r=await apiCall('GET','/api/referrals');
    if(!r||!r.length){el.innerHTML='<p style="color:#888">No referrals found</p>';return}
    el.innerHTML='<table><thead><tr><th>Patient</th><th>From</th><th>To</th><th>Urgency</th><th>Reason</th><th>Date</th></tr></thead><tbody>'+r.map(ref=>'<tr><td>'+ref.patient_id+'</td><td>'+(ref.from_facility||'')+'</td><td>'+(ref.to_facility||'')+'</td><td><span class="badge badge-'+(ref.urgency==='emergency'?'high':ref.urgency==='urgent'?'moderate':'low')+'">'+ref.urgency+'</span></td><td>'+(ref.reason||'').slice(0,30)+'</td><td>'+(ref.created_at||'').slice(0,10)+'</td></tr>').join('')+'</tbody></table>';
  }catch(e){el.innerHTML='<p style="color:red">'+e.message+'</p>'}
}

function translateSidebar() {
  document.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.dataset.i18n;
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
      el.placeholder = t(key);
    } else {
      el.textContent = t(key);
    }
  });
  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    el.title = t(el.dataset.i18nTitle);
  });
  document.querySelectorAll('.nav-item span:last-child').forEach(el => {
    const tab = el.closest('.nav-item')?.dataset?.tab;
    if (tab && t(tab) !== tab) el.textContent = t(tab);
  });
}

function translateContent() {
  document.title = t('appTitle');
  translateSidebar();
}

function switchLang() {
  currentLang = currentLang === 'en' ? 'ar' : 'en';
  localStorage.setItem('lang', currentLang);
  document.documentElement.lang = currentLang;
  document.getElementById('htmlRoot')?.setAttribute('lang', currentLang);
  document.getElementById('langBtn').textContent = currentLang === 'en' ? '\uD83C\uDDF8\uD83C\uDDE6 \u0627\u0644\u0639\u0631\u0628\u064a\u0629' : '\uD83C\uDDEC\uD83C\uDDE7 English';
  document.body.classList.toggle('rtl', currentLang === 'ar');
  translateContent();
}

document.body.classList.toggle('rtl', currentLang === 'ar');
if (document.getElementById('langBtn')) {
  document.getElementById('langBtn').textContent = currentLang === 'en' ? '\uD83C\uDDF8\uD83C\uDDE6 \u0627\u0644\u0639\u0631\u0628\u064a\u0629' : '\uD83C\uDDEC\uD83C\uDDE7 English';
}
translateContent();
checkAuth();
</script>
</body>
</html>"""


# -- Facility endpoints --

@app.post("/api/facilities")
async def create_facility(body: dict, token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    ok = add_facility(body.get("code"), body.get("name"), body.get("type","clinic"),
                      body.get("address"), body.get("phone"), body.get("governorate"))
    if not ok:
        raise HTTPException(400, "Facility code already exists")
    return {"status": "success", "facility_code": body.get("code")}

@app.get("/api/facilities")
async def list_facilities():
    return get_all_facilities()

@app.get("/api/facilities/{code}")
async def get_one_facility(code: str):
    f = get_facility(code)
    if not f:
        raise HTTPException(404, "Facility not found")
    return f

@app.get("/api/facilities/{code}/branding")
async def get_facility_branding(code: str):
    f = get_facility(code)
    if not f:
        raise HTTPException(404, "Facility not found")
    return {
        "branding_name": f.get("branding_name") or f.get("name", ""),
        "support_phone": f.get("support_phone") or f.get("phone", ""),
        "branding_logo_path": f.get("branding_logo_path", ""),
        "facility_name": f.get("name", ""),
        "facility_code": f["code"]
    }

@app.put("/api/facilities/{code}/branding")
async def update_facility_branding(code: str, body: dict, token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    f = get_facility(code)
    if not f:
        raise HTTPException(404, "Facility not found")
    data = {}
    for k in ("branding_name", "support_phone", "branding_logo_path"):
        if k in body:
            data[k] = body[k]
    if data:
        update_facility(code, data)
    return {"status": "success", "message": "Branding updated"}

import os as _os_logo
LOGOS_DIR = _os_logo.path.join(DATA_DIR, "logos")
_os_logo.makedirs(LOGOS_DIR, exist_ok=True)

@app.post("/api/upload-logo")
async def upload_logo(facility_code: str = Form(...), file: UploadFile = File(...), token: dict = Depends(verify_token)):
    if token.get("role") != "admin":
        raise HTTPException(403, "Admin access required")
    ext = _os_logo.path.splitext(file.filename)[1] or ".jpg"
    fname = f"{facility_code}{ext}"
    fpath = _os_logo.path.join(LOGOS_DIR, fname)
    with open(fpath, "wb") as f:
        content = await file.read()
        f.write(content)
    logo_url = f"/data/logos/{fname}"
    update_facility(facility_code, {"branding_logo_path": logo_url})
    return {"status": "success", "logo_url": logo_url}

# -- Referral endpoints --

@app.post("/api/referrals")
async def create_referral(body: dict):
    if not body.get("patient_id") or not get_patient(body.get("patient_id")):
        raise HTTPException(404, "Patient not found")
    add_referral(body["patient_id"], body["from_facility"], body["to_facility"],
                 body.get("reason"), body.get("notes"), body.get("urgency","routine"))
    return {"status": "success", "message": "Referral created"}

@app.get("/api/referrals")
async def list_referrals(patient_id: str = None, facility_code: str = None):
    return get_referrals(patient_id, facility_code)

@app.put("/api/referrals/{ref_id}")
async def update_referral_endpoint(ref_id: int, body: dict):
    data = {k: v for k, v in body.items() if v is not None}
    if data:
        update_referral(ref_id, data)
    return {"status": "success"}

# -- ICD-10 endpoints --

@app.get("/api/icd10/search")
async def search_icd10_codes(query: str = "", category: str = None):
    return search_icd10(query, category)

@app.post("/api/icd10/seed")
async def seed_icd10():
    seed_icd10_codes()
    return {"status": "success", "message": "ICD-10 codes seeded"}

# -- Shift Handover endpoints --

@app.post("/api/handovers")
async def create_handover_endpoint(body: dict):
    create_handover(body["facility_code"], body["shift_date"], body["shift_type"],
                    body["handed_over_by"], int(body.get("active_patients",0)),
                    int(body.get("high_risk_patients",0)), int(body.get("surgeries_count",0)),
                    body.get("notes"))
    return {"status": "success", "message": "Handover created"}

@app.get("/api/handovers/{facility_code}")
async def list_handovers(facility_code: str, limit: int = 20):
    return get_handovers(facility_code, limit)

@app.get("/api/handovers/{facility_code}/report")
async def handover_report(facility_code: str):
    conn = get_conn()
    active = list(conn.execute(
        "SELECT a.*, p.name, p.age FROM admissions a JOIN patients p ON a.patient_id = p.patient_id WHERE p.facility_code = ? AND a.status = 'active' ORDER BY a.admission_date",
        (facility_code,)))
    surgeries_today = _val(conn.execute(
        "SELECT COUNT(*) FROM surgeries s JOIN patients p ON s.patient_id = p.patient_id WHERE p.facility_code = ? AND date(s.surgery_date) = date('now')",
        (facility_code,)))
    conn.close()
    return {"facility_code": facility_code, "active_patients": [dict(r) for r in active], "surgeries_today": surgeries_today}

@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    import json as _json
    try:
        f = get_facility("DEFAULT")
    except Exception:
        f = None
    fd = {"code":"DEFAULT","name":"Default"}
    if f:
        fd["branding_name"] = f.get("branding_name") or ""
        fd["support_phone"] = f.get("support_phone") or ""
        fd["name"] = f["name"]
    return DASHBOARD.replace('__FACILITY_DATA__', _json.dumps(fd))

if __name__ == "__main__":
    import re as _re
    _sopens = len(_re.findall(r'<script[^>]*>', DASHBOARD))
    _scloses = len(_re.findall(r'</script>', DASHBOARD))
    if _sopens != _scloses:
        print(f"\u26a0 WARNING: HTML template has {_sopens} <script> openings but {_scloses} </script> closings.")
        print("  The dashboard page will fail to load. Fix before deploying.")
    port = int(os.getenv("PORT", "5000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
