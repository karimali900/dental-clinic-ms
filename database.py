import os
import sys
import json
import sqlite3
import time
from datetime import datetime
from typing import Optional

DB_URL = os.getenv("DATABASE_URL", "")


def base_dir():
    """Resolve the app's home folder: the exe's folder when frozen (PyInstaller),
    otherwise this script's folder. Keeps the database next to the app so the
    data survives restarts and USB portability is preserved."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))
USE_POSTGRES = "postgresql" in DB_URL

if USE_POSTGRES:
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        USE_POSTGRES = False


class DBConnection:
    def __init__(self):
        if USE_POSTGRES:
            for attempt in range(30):
                try:
                    self._pg = psycopg2.connect(DB_URL, connect_timeout=2)
                    self._pg.autocommit = True
                    self._sqlite = None
                    return
                except Exception:
                    if attempt == 29:
                        raise
                    time.sleep(1)
        else:
            _db_dir = os.path.join(base_dir(), "data")
            os.makedirs(_db_dir, exist_ok=True)
            self._sqlite = sqlite3.connect(os.path.join(_db_dir, "dental_clinic.db"))
            self._sqlite.row_factory = sqlite3.Row
            self._sqlite.isolation_level = None
            self._sqlite.execute("PRAGMA journal_mode=WAL")
            self._sqlite.execute("PRAGMA foreign_keys = ON")
            self._pg = None

    def execute(self, sql, params=None):
        if self._pg:
            cur = self._pg.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(sql, params or ())
            return cur
        return self._sqlite.execute(sql, params or ())

    def close(self):
        if self._pg:
            self._pg.close()
        elif self._sqlite:
            self._sqlite.close()


def get_conn():
    return DBConnection()


def _val(cur):
    row = cur.fetchone()
    if not row:
        return None
    if isinstance(row, dict):
        vals = list(row.values())
        return vals[0] if vals else None
    return row[0]


def _migrate_sqlite(conn):
    """Add new columns to existing tables for SQLite."""
    migrations = [
        ("patients", [
            ("phone", "TEXT"),
            ("email", "TEXT"),
            ("date_of_birth", "TEXT"),
            ("address", "TEXT"),
            ("emergency_contact_name", "TEXT"),
            ("emergency_contact_phone", "TEXT"),
            ("blood_type", "TEXT"),
            ("photo_path", "TEXT"),
            ("last_dental_visit", "TEXT"),
            ("oral_hygiene", "TEXT"),
            ("dental_insurance", "TEXT"),
            ("facility_code", "TEXT DEFAULT 'DEFAULT'"),
        ]),
        ("users", [
            ("approved", "INT DEFAULT 0"),
            ("facility_code", "TEXT DEFAULT 'DEFAULT'"),
        ]),
        ("investigations", [
            ("file_path", "TEXT"),
        ]),
    ]
    for table, columns in migrations:
        for col_name, col_type in columns:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
            except sqlite3.OperationalError:
                pass


def init_db():
    conn = get_conn()
    if USE_POSTGRES:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS patients (
                patient_id VARCHAR(50) PRIMARY KEY,
                name VARCHAR(200),
                age INT,
                date_of_birth VARCHAR(20),
                gender VARCHAR(10),
                phone VARCHAR(20),
                email VARCHAR(200),
                address TEXT,
                emergency_contact_name VARCHAR(200),
                emergency_contact_phone VARCHAR(20),
                blood_type VARCHAR(5),
                photo_path TEXT,
                occupation VARCHAR(200),
                medical_history_json JSONB,
                allergy_json JSONB,
                family_history_json JSONB,
                smoking_status VARCHAR(20) DEFAULT 'never',
                chief_complaint TEXT,
                last_dental_visit DATE,
                oral_hygiene TEXT,
                dental_insurance TEXT,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(100) UNIQUE NOT NULL,
                hashed_password VARCHAR(200) NOT NULL,
                role VARCHAR(20) DEFAULT 'clinician',
                approved BOOLEAN DEFAULT FALSE,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS facilities (
                code VARCHAR(50) PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                type VARCHAR(20) DEFAULT 'clinic',
                address TEXT,
                phone VARCHAR(20),
                governorate VARCHAR(100),
                is_active INT DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for col in ['branding_name', 'support_phone', 'branding_logo_path']:
            try:
                conn.execute(f"ALTER TABLE facilities ADD COLUMN {col} TEXT")
            except Exception:
                pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS admissions (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                ward_type VARCHAR(30) DEFAULT 'day_case',
                bed_number VARCHAR(20),
                admission_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                admission_reason TEXT,
                admitted_by VARCHAR(100),
                status VARCHAR(20) DEFAULT 'active',
                discharge_date TIMESTAMP,
                discharge_summary TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigations (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                test_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                test_type VARCHAR(100),
                result TEXT,
                normal_range VARCHAR(100),
                notes TEXT,
                file_path TEXT,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                from_facility VARCHAR(50) NOT NULL,
                to_facility VARCHAR(50) NOT NULL,
                referral_reason TEXT,
                referral_notes TEXT,
                urgency VARCHAR(20) DEFAULT 'routine',
                status VARCHAR(20) DEFAULT 'pending',
                accepted_by VARCHAR(100),
                outcome TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS icd10_codes (
                code VARCHAR(20) PRIMARY KEY,
                title_ar TEXT,
                title_en TEXT,
                category VARCHAR(50)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS shift_handovers (
                id SERIAL PRIMARY KEY,
                facility_code VARCHAR(50) REFERENCES facilities(code),
                shift_date DATE NOT NULL,
                shift_type VARCHAR(20) NOT NULL,
                handed_over_by VARCHAR(100) NOT NULL,
                received_by VARCHAR(100),
                active_patients INT DEFAULT 0,
                high_risk_patients INT DEFAULT 0,
                procedures_count INT DEFAULT 0,
                notes TEXT,
                status VARCHAR(20) DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS medical_images (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                image_type VARCHAR(50),
                file_path TEXT,
                description TEXT,
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS follow_ups (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                follow_up_date DATE NOT NULL,
                type VARCHAR(50) DEFAULT 'routine',
                status VARCHAR(20) DEFAULT 'pending',
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_exams (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                exam_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                exam_type VARCHAR(30) DEFAULT 'comprehensive',
                tooth_numbering_system VARCHAR(10) DEFAULT 'FDI',
                caries_detected TEXT,
                periodontal_pocket_depths TEXT,
                bleeding_on_probing BOOLEAN DEFAULT FALSE,
                plaque_index INT DEFAULT 0,
                gingival_index INT DEFAULT 0,
                mobility_grade INT DEFAULT 0,
                furcation_grade INT DEFAULT 0,
                occlusion TEXT,
                soft_tissue_findings TEXT,
                tmj_findings TEXT,
                oral_hygiene VARCHAR(10) DEFAULT 'fair',
                notes TEXT,
                physician VARCHAR(100),
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_surgeries (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                surgery_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                surgery_type VARCHAR(50) NOT NULL,
                tooth_number VARCHAR(20),
                quadrant VARCHAR(5),
                surgeon VARCHAR(100),
                preop_notes TEXT,
                postop_notes TEXT,
                complications TEXT,
                anesthesia_type VARCHAR(20) DEFAULT 'local',
                implant_details TEXT,
                status VARCHAR(20) DEFAULT 'scheduled',
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_xrays (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                xray_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                xray_type VARCHAR(30) NOT NULL,
                tooth_number VARCHAR(20),
                findings TEXT,
                impression TEXT,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS treatment_plans (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                plan_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                tooth_number VARCHAR(20),
                diagnosis TEXT,
                procedure TEXT,
                priority VARCHAR(10) DEFAULT 'elective',
                cost_estimate DECIMAL(10,2),
                status VARCHAR(20) DEFAULT 'planned',
                notes TEXT,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS periodontal_charts (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                chart_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                quadrant VARCHAR(5),
                tooth_number VARCHAR(20),
                site VARCHAR(10),
                pocket_depth_mm DECIMAL(4,1),
                recession_mm DECIMAL(4,1),
                bleeding_on_probing BOOLEAN DEFAULT FALSE,
                mobility_grade INT DEFAULT 0,
                furcation_grade INT DEFAULT 0,
                notes TEXT,
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prescriptions (
                id SERIAL PRIMARY KEY,
                patient_id VARCHAR(50) REFERENCES patients(patient_id),
                prescription_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                medication VARCHAR(200),
                dosage VARCHAR(100),
                frequency VARCHAR(100),
                duration VARCHAR(100),
                notes TEXT,
                prescribed_by VARCHAR(100),
                facility_code VARCHAR(50) DEFAULT 'DEFAULT'
            )
        """)
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS patients (
                patient_id TEXT PRIMARY KEY,
                name TEXT,
                age INT,
                date_of_birth TEXT,
                gender TEXT,
                phone TEXT,
                email TEXT,
                address TEXT,
                emergency_contact_name TEXT,
                emergency_contact_phone TEXT,
                blood_type TEXT,
                photo_path TEXT,
                occupation TEXT,
                medical_history_json TEXT,
                allergy_json TEXT,
                family_history_json TEXT,
                smoking_status TEXT DEFAULT 'never',
                chief_complaint TEXT,
                last_dental_visit TEXT,
                oral_hygiene TEXT,
                dental_insurance TEXT,
                facility_code TEXT DEFAULT 'DEFAULT',
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                role TEXT DEFAULT 'clinician',
                approved INT DEFAULT 0,
                facility_code TEXT DEFAULT 'DEFAULT',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS facilities (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                type TEXT DEFAULT 'clinic',
                address TEXT,
                phone TEXT,
                governorate TEXT,
                is_active INT DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS admissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                ward_type TEXT DEFAULT 'day_case',
                bed_number TEXT,
                admission_date TEXT DEFAULT (datetime('now')),
                admission_reason TEXT,
                admitted_by TEXT,
                status TEXT DEFAULT 'active',
                discharge_date TEXT,
                discharge_summary TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS investigations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                test_date TEXT DEFAULT (datetime('now')),
                test_type TEXT,
                result TEXT,
                normal_range TEXT,
                notes TEXT,
                file_path TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                from_facility TEXT NOT NULL,
                to_facility TEXT NOT NULL,
                referral_reason TEXT,
                referral_notes TEXT,
                urgency TEXT DEFAULT 'routine',
                status TEXT DEFAULT 'pending',
                accepted_by TEXT,
                outcome TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS icd10_codes (
                code TEXT PRIMARY KEY,
                title_ar TEXT,
                title_en TEXT,
                category TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS shift_handovers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                facility_code TEXT REFERENCES facilities(code),
                shift_date TEXT NOT NULL,
                shift_type TEXT NOT NULL,
                handed_over_by TEXT NOT NULL,
                received_by TEXT,
                active_patients INT DEFAULT 0,
                high_risk_patients INT DEFAULT 0,
                procedures_count INT DEFAULT 0,
                notes TEXT,
                status TEXT DEFAULT 'active',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS medical_images (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                image_type TEXT,
                file_path TEXT,
                description TEXT,
                notes TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS follow_ups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                follow_up_date TEXT NOT NULL,
                type TEXT DEFAULT 'routine',
                status TEXT DEFAULT 'pending',
                notes TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                exam_date TEXT DEFAULT (datetime('now')),
                exam_type TEXT DEFAULT 'comprehensive',
                tooth_numbering_system TEXT DEFAULT 'FDI',
                caries_detected TEXT,
                periodontal_pocket_depths TEXT,
                bleeding_on_probing INT DEFAULT 0,
                plaque_index INT DEFAULT 0,
                gingival_index INT DEFAULT 0,
                mobility_grade INT DEFAULT 0,
                furcation_grade INT DEFAULT 0,
                occlusion TEXT,
                soft_tissue_findings TEXT,
                tmj_findings TEXT,
                oral_hygiene TEXT DEFAULT 'fair',
                notes TEXT,
                physician TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_surgeries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                surgery_date TEXT DEFAULT (datetime('now')),
                surgery_type TEXT NOT NULL,
                tooth_number TEXT,
                quadrant TEXT,
                surgeon TEXT,
                preop_notes TEXT,
                postop_notes TEXT,
                complications TEXT,
                anesthesia_type TEXT DEFAULT 'local',
                implant_details TEXT,
                status TEXT DEFAULT 'scheduled',
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dental_xrays (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                xray_date TEXT DEFAULT (datetime('now')),
                xray_type TEXT NOT NULL,
                tooth_number TEXT,
                findings TEXT,
                impression TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS treatment_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                plan_date TEXT DEFAULT (datetime('now')),
                tooth_number TEXT,
                diagnosis TEXT,
                procedure TEXT,
                priority TEXT DEFAULT 'elective',
                cost_estimate REAL,
                status TEXT DEFAULT 'planned',
                notes TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS periodontal_charts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                chart_date TEXT DEFAULT (datetime('now')),
                quadrant TEXT,
                tooth_number TEXT,
                site TEXT,
                pocket_depth_mm REAL,
                recession_mm REAL,
                bleeding_on_probing INT DEFAULT 0,
                mobility_grade INT DEFAULT 0,
                furcation_grade INT DEFAULT 0,
                notes TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prescriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                patient_id TEXT REFERENCES patients(patient_id),
                prescription_date TEXT DEFAULT (datetime('now')),
                medication TEXT,
                dosage TEXT,
                frequency TEXT,
                duration TEXT,
                notes TEXT,
                prescribed_by TEXT,
                facility_code TEXT DEFAULT 'DEFAULT'
            )
        """)
        _migrate_sqlite(conn)
    conn.close()


# ── Patient Functions ──

def add_patient(patient_id, name, age=None, date_of_birth=None, gender=None,
                phone=None, email=None, address=None,
                emergency_contact_name=None, emergency_contact_phone=None,
                blood_type=None, photo_path=None, occupation=None,
                medical_history_json=None, allergy_json=None,
                family_history_json=None, smoking_status='never',
                chief_complaint=None, last_dental_visit=None,
                oral_hygiene=None, dental_insurance=None, facility_code='DEFAULT'):
    conn = get_conn()
    med = json.dumps(medical_history_json, default=str) if medical_history_json else None
    allg = json.dumps(allergy_json, default=str) if allergy_json else None
    fam = json.dumps(family_history_json, default=str) if family_history_json else None
    if USE_POSTGRES:
        conn.execute(
            "INSERT INTO patients (patient_id, name, age, date_of_birth, gender, phone, email, address, "
            "emergency_contact_name, emergency_contact_phone, blood_type, photo_path, occupation, "
            "medical_history_json, allergy_json, family_history_json, smoking_status, chief_complaint, "
            "last_dental_visit, oral_hygiene, dental_insurance, facility_code) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (patient_id) DO NOTHING",
            (patient_id, name, age, date_of_birth, gender, phone, email, address,
             emergency_contact_name, emergency_contact_phone, blood_type, photo_path, occupation,
             med, allg, fam, smoking_status, chief_complaint,
             last_dental_visit, oral_hygiene, dental_insurance, facility_code)
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO patients (patient_id, name, age, date_of_birth, gender, phone, email, address, "
            "emergency_contact_name, emergency_contact_phone, blood_type, photo_path, occupation, "
            "medical_history_json, allergy_json, family_history_json, smoking_status, chief_complaint, "
            "last_dental_visit, oral_hygiene, dental_insurance, facility_code) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (patient_id, name, age, date_of_birth, gender, phone, email, address,
             emergency_contact_name, emergency_contact_phone, blood_type, photo_path, occupation,
             med, allg, fam, smoking_status, chief_complaint,
             last_dental_visit, oral_hygiene, dental_insurance, facility_code)
        )
    conn.close()


def update_patient(patient_id, **kwargs):
    conn = get_conn()
    allowed = {"name", "age", "date_of_birth", "gender", "phone", "email", "address",
               "emergency_contact_name", "emergency_contact_phone", "blood_type", "photo_path",
               "occupation", "medical_history_json", "allergy_json", "family_history_json",
               "smoking_status", "chief_complaint", "last_dental_visit", "oral_hygiene", "dental_insurance"}
    updates = []
    params = []
    for k, v in kwargs.items():
        if k not in allowed or v is None:
            continue
        if k in ("medical_history_json", "allergy_json", "family_history_json") and isinstance(v, (dict, list)):
            v = json.dumps(v, default=str)
        updates.append(f"{k} = {'%s' if USE_POSTGRES else '?'}")
        params.append(v)
    if not updates:
        conn.close()
        return False
    params.append(patient_id)
    sql = f"UPDATE patients SET {', '.join(updates)} WHERE patient_id = {'%s' if USE_POSTGRES else '?'}"
    conn.execute(sql, params)
    conn.close()
    return True


def delete_patient(patient_id):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    tables = ["referrals", "follow_ups", "medical_images", "admissions", "investigations",
              "dental_exams", "dental_surgeries", "dental_xrays", "treatment_plans",
              "periodontal_charts", "prescriptions", "patients"]
    for table in tables:
        conn.execute(f"DELETE FROM {table} WHERE patient_id = {ph}", (patient_id,))
    conn.close()


def get_patient(patient_id):
    conn = get_conn()
    cur = conn.execute("SELECT * FROM patients WHERE patient_id = ?" if not USE_POSTGRES else
                       "SELECT * FROM patients WHERE patient_id = %s", (patient_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        d = dict(row)
        for jf in ("medical_history_json", "allergy_json", "family_history_json"):
            if d.get(jf) and isinstance(d[jf], str):
                try:
                    d[jf] = json.loads(d[jf])
                except (json.JSONDecodeError, TypeError):
                    pass
        return d
    return None


def get_all_patients(page=1, per_page=20, facility_code=None):
    conn = get_conn()
    offset = (page - 1) * per_page
    if facility_code:
        ph = "?" if not USE_POSTGRES else "%s"
        if USE_POSTGRES:
            cur = conn.execute(f"SELECT * FROM patients WHERE facility_code = {ph} ORDER BY created_at DESC LIMIT %s OFFSET %s", (facility_code, per_page, offset))
            total = _val(conn.execute(f"SELECT COUNT(*) FROM patients WHERE facility_code = {ph}", (facility_code,)))
        else:
            cur = conn.execute(f"SELECT * FROM patients WHERE facility_code = ? ORDER BY created_at DESC LIMIT ? OFFSET ?", (facility_code, per_page, offset))
            total = _val(conn.execute(f"SELECT COUNT(*) FROM patients WHERE facility_code = ?", (facility_code,)))
    else:
        if USE_POSTGRES:
            cur = conn.execute("SELECT * FROM patients ORDER BY created_at DESC LIMIT %s OFFSET %s", (per_page, offset))
            total = _val(conn.execute("SELECT COUNT(*) FROM patients"))
        else:
            cur = conn.execute("SELECT * FROM patients ORDER BY created_at DESC LIMIT ? OFFSET ?", (per_page, offset))
            total = _val(conn.execute("SELECT COUNT(*) FROM patients"))
    rows = cur.fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        for jf in ("medical_history_json", "allergy_json", "family_history_json"):
            if d.get(jf) and isinstance(d[jf], str):
                try:
                    d[jf] = json.loads(d[jf])
                except (json.JSONDecodeError, TypeError):
                    pass
        result.append(d)
    return result, total


# ── User Functions ──

def create_user(username, hashed_password, role="clinician"):
    conn = get_conn()
    existing_count = _val(conn.execute("SELECT COUNT(*) FROM users"))
    approved = 1 if existing_count == 0 else 0
    admin_role = "admin" if existing_count == 0 else role
    if USE_POSTGRES:
        conn.execute(
            "INSERT INTO users (username, hashed_password, role, approved) VALUES (%s, %s, %s, %s) ON CONFLICT (username) DO NOTHING",
            (username, hashed_password, admin_role, approved)
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO users (username, hashed_password, role, approved) VALUES (?, ?, ?, ?)",
            (username, hashed_password, admin_role, approved)
        )
    conn.close()


def get_user(username):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM users WHERE username = %s", (username,))
    else:
        cur = conn.execute("SELECT * FROM users WHERE username = ?", (username,))
    row = cur.fetchone()
    conn.close()
    if row:
        return dict(row)
    return None


def approve_user(username):
    conn = get_conn()
    conn.execute("UPDATE users SET approved = 1 WHERE username = ?" if not USE_POSTGRES else
                 "UPDATE users SET approved = TRUE WHERE username = %s", (username,))
    conn.close()


def reject_user(username):
    conn = get_conn()
    conn.execute("DELETE FROM users WHERE username = ?" if not USE_POSTGRES else
                 "DELETE FROM users WHERE username = %s", (username,))
    conn.close()


def get_pending_users():
    conn = get_conn()
    cur = conn.execute("SELECT id, username, role, created_at FROM users WHERE approved = 0" if not USE_POSTGRES else
                       "SELECT id, username, role, created_at FROM users WHERE approved = FALSE")
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Dental Exam Functions ──

def add_dental_exam(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO dental_exams (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        exam_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO dental_exams (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        exam_id = cur.lastrowid
    conn.close()
    return exam_id


def update_dental_exam(exam_id, data):
    if not data:
        return
    conn = get_conn()
    updates = []
    params = []
    for k, v in data.items():
        updates.append(f"{k} = {'%s' if USE_POSTGRES else '?'}")
        params.append(v)
    params.append(exam_id)
    sql = f"UPDATE dental_exams SET {', '.join(updates)} WHERE id = {'%s' if USE_POSTGRES else '?'}"
    conn.execute(sql, params)
    conn.close()


def delete_dental_exam(exam_id):
    conn = get_conn()
    conn.execute("DELETE FROM dental_exams WHERE id = ?" if not USE_POSTGRES else
                 "DELETE FROM dental_exams WHERE id = %s", (exam_id,))
    conn.close()


def get_dental_exams(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM dental_exams WHERE patient_id = %s ORDER BY exam_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM dental_exams WHERE patient_id = ? ORDER BY exam_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        for jf in ("caries_detected", "periodontal_pocket_depths"):
            if d.get(jf) and isinstance(d[jf], str):
                try:
                    d[jf] = json.loads(d[jf])
                except (json.JSONDecodeError, TypeError):
                    pass
        result.append(d)
    return result


def get_dental_exam(exam_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM dental_exams WHERE id = %s", (exam_id,))
    else:
        cur = conn.execute("SELECT * FROM dental_exams WHERE id = ?", (exam_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        d = dict(row)
        for jf in ("caries_detected", "periodontal_pocket_depths"):
            if d.get(jf) and isinstance(d[jf], str):
                try:
                    d[jf] = json.loads(d[jf])
                except (json.JSONDecodeError, TypeError):
                    pass
        return d
    return None


# ── Dental Surgery Functions ──

def add_dental_surgery(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO dental_surgeries (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        surgery_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO dental_surgeries (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        surgery_id = cur.lastrowid
    conn.close()
    return surgery_id


def update_dental_surgery(surgery_id, data):
    if not data:
        return
    conn = get_conn()
    updates = []
    params = []
    for k, v in data.items():
        updates.append(f"{k} = {'%s' if USE_POSTGRES else '?'}")
        params.append(v)
    params.append(surgery_id)
    sql = f"UPDATE dental_surgeries SET {', '.join(updates)} WHERE id = {'%s' if USE_POSTGRES else '?'}"
    conn.execute(sql, params)
    conn.close()


def delete_dental_surgery(surgery_id):
    conn = get_conn()
    conn.execute("DELETE FROM dental_surgeries WHERE id = ?" if not USE_POSTGRES else
                 "DELETE FROM dental_surgeries WHERE id = %s", (surgery_id,))
    conn.close()


def get_dental_surgeries(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM dental_surgeries WHERE patient_id = %s ORDER BY surgery_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM dental_surgeries WHERE patient_id = ? ORDER BY surgery_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Dental Xray Functions ──

def add_dental_xray(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO dental_xrays (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        xray_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO dental_xrays (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        xray_id = cur.lastrowid
    conn.close()
    return xray_id


def get_dental_xrays(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM dental_xrays WHERE patient_id = %s ORDER BY xray_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM dental_xrays WHERE patient_id = ? ORDER BY xray_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Treatment Plan Functions ──

def add_treatment_plan(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO treatment_plans (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        plan_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO treatment_plans (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        plan_id = cur.lastrowid
    conn.close()
    return plan_id


def update_treatment_plan(plan_id, data):
    if not data:
        return
    conn = get_conn()
    updates = []
    params = []
    for k, v in data.items():
        updates.append(f"{k} = {'%s' if USE_POSTGRES else '?'}")
        params.append(v)
    params.append(plan_id)
    sql = f"UPDATE treatment_plans SET {', '.join(updates)} WHERE id = {'%s' if USE_POSTGRES else '?'}"
    conn.execute(sql, params)
    conn.close()


def delete_treatment_plan(plan_id):
    conn = get_conn()
    conn.execute("DELETE FROM treatment_plans WHERE id = ?" if not USE_POSTGRES else
                 "DELETE FROM treatment_plans WHERE id = %s", (plan_id,))
    conn.close()


def get_treatment_plans(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM treatment_plans WHERE patient_id = %s ORDER BY plan_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM treatment_plans WHERE patient_id = ? ORDER BY plan_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Periodontal Chart Functions ──

def add_periodontal_chart(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO periodontal_charts (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        chart_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO periodontal_charts (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        chart_id = cur.lastrowid
    conn.close()
    return chart_id


def get_periodontal_charts(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM periodontal_charts WHERE patient_id = %s ORDER BY chart_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM periodontal_charts WHERE patient_id = ? ORDER BY chart_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Prescription Functions ──

def add_prescription(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO prescriptions (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        rx_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO prescriptions (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        rx_id = cur.lastrowid
    conn.close()
    return rx_id


def get_prescriptions(patient_id):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute("SELECT * FROM prescriptions WHERE patient_id = %s ORDER BY prescription_date DESC", (patient_id,))
    else:
        cur = conn.execute("SELECT * FROM prescriptions WHERE patient_id = ? ORDER BY prescription_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Admission Functions ──

def add_admission(patient_id, ward_type='day_case', bed_number=None, admission_reason=None, admitted_by=None):
    conn = get_conn()
    if USE_POSTGRES:
        cur = conn.execute(
            "INSERT INTO admissions (patient_id, ward_type, bed_number, admission_reason, admitted_by) "
            "VALUES (%s,%s,%s,%s,%s) RETURNING id",
            (patient_id, ward_type, bed_number, admission_reason, admitted_by)
        )
        admission_id = cur.fetchone()["id"]
    else:
        conn.execute(
            "INSERT INTO admissions (patient_id, ward_type, bed_number, admission_reason, admitted_by) "
            "VALUES (?,?,?,?,?)",
            (patient_id, ward_type, bed_number, admission_reason, admitted_by)
        )
        admission_id = conn._sqlite.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return admission_id


def discharge_patient(admission_id, discharge_summary=None):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    timestamp = "CURRENT_TIMESTAMP" if USE_POSTGRES else "datetime('now')"
    conn.execute(
        f"UPDATE admissions SET status = 'discharged', discharge_date = {timestamp}, discharge_summary = {ph} WHERE id = {ph}",
        (discharge_summary, admission_id)
    )
    conn.close()


def get_admissions(patient_id=None, status=None):
    conn = get_conn()
    sql = "SELECT a.*, p.name as patient_name FROM admissions a JOIN patients p ON a.patient_id = p.patient_id"
    params = []
    clauses = []
    if patient_id:
        clauses.append(f"a.patient_id = {'%s' if USE_POSTGRES else '?'}")
        params.append(patient_id)
    if status:
        clauses.append(f"a.status = {'%s' if USE_POSTGRES else '?'}")
        params.append(status)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY a.admission_date DESC"
    cur = conn.execute(sql, params)
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_ward_stats():
    conn = get_conn()
    cur = conn.execute("SELECT ward_type, COUNT(*) as count FROM admissions WHERE status = 'active' GROUP BY ward_type")
    by_ward = {r["ward_type"]: r["count"] for r in cur.fetchall()} if not USE_POSTGRES else {}
    total = _val(conn.execute("SELECT COUNT(*) FROM admissions WHERE status = 'active'"))
    procedures_today = _val(conn.execute(
        "SELECT COUNT(*) FROM dental_surgeries WHERE DATE(surgery_date) = DATE('now') AND status = 'completed'" if not USE_POSTGRES else
        "SELECT COUNT(*) FROM dental_surgeries WHERE surgery_date::date = CURRENT_DATE AND status = 'completed'"
    ))
    conn.close()
    return {
        "total_active": total or 0,
        "by_ward": by_ward,
        "procedures_today": procedures_today or 0,
    }


# ── Investigation Functions ──

def add_investigation(patient_id, data):
    if not data:
        return None
    conn = get_conn()
    cols = ", ".join(data.keys())
    vals = ", ".join([("%s" if USE_POSTGRES else "?") for _ in data])
    if USE_POSTGRES:
        cur = conn.execute(f"INSERT INTO investigations (patient_id, {cols}) VALUES (%s, {vals}) RETURNING id", (patient_id, *data.values()))
        inv_id = cur.fetchone()[0]
    else:
        cur = conn.execute(f"INSERT INTO investigations (patient_id, {cols}) VALUES (?, {vals})", (patient_id, *data.values()))
        inv_id = cur.lastrowid
    conn.close()
    return inv_id


def update_investigation(inv_id, data):
    if not data:
        return
    conn = get_conn()
    set_clause = ", ".join([f"{k} = ?" for k in data])
    conn.execute(f"UPDATE investigations SET {set_clause} WHERE id = ?", (*data.values(), inv_id))
    conn.close()


def get_investigations(patient_id):
    conn = get_conn()
    cur = conn.execute("SELECT * FROM investigations WHERE patient_id = ? ORDER BY test_date DESC" if not USE_POSTGRES else
                       "SELECT * FROM investigations WHERE patient_id = %s ORDER BY test_date DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Medical Image Functions ──

def add_medical_image(patient_id, image_type, file_path, description=None, notes=None):
    conn = get_conn()
    if USE_POSTGRES:
        conn.execute(
            "INSERT INTO medical_images (patient_id, image_type, file_path, description, notes) VALUES (%s,%s,%s,%s,%s)",
            (patient_id, image_type, file_path, description, notes)
        )
    else:
        conn.execute(
            "INSERT INTO medical_images (patient_id, image_type, file_path, description, notes) VALUES (?,?,?,?,?)",
            (patient_id, image_type, file_path, description, notes)
        )
    conn.close()


def get_medical_images(patient_id):
    conn = get_conn()
    cur = conn.execute("SELECT * FROM medical_images WHERE patient_id = ? ORDER BY created_at DESC" if not USE_POSTGRES else
                       "SELECT * FROM medical_images WHERE patient_id = %s ORDER BY created_at DESC", (patient_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_medical_image(image_id):
    conn = get_conn()
    cur = conn.execute("SELECT file_path FROM medical_images WHERE id = ?" if not USE_POSTGRES else
                       "SELECT file_path FROM medical_images WHERE id = %s", (image_id,))
    row = cur.fetchone()
    if row:
        path = row["file_path"]
        if path and os.path.exists(path):
            os.remove(path)
    conn.execute("DELETE FROM medical_images WHERE id = ?" if not USE_POSTGRES else
                 "DELETE FROM medical_images WHERE id = %s", (image_id,))
    conn.close()


# ── Facility Management ──

def add_facility(code, name, type_='clinic', address=None, phone=None, governorate=None):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    try:
        conn.execute(f"INSERT INTO facilities (code, name, type, address, phone, governorate) VALUES ({ph},{ph},{ph},{ph},{ph},{ph})",
                     (code, name, type_, address, phone, governorate))
        conn.close()
        return True
    except Exception:
        conn.close()
        return False


def get_facility(code):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    cur = conn.execute(f"SELECT * FROM facilities WHERE code = {ph}", (code,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_facilities():
    conn = get_conn()
    cur = conn.execute("SELECT * FROM facilities ORDER BY name")
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_facility(code, data):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    updates = [f"{k} = {ph}" for k in data]
    params = list(data.values()) + [code]
    conn.execute(f"UPDATE facilities SET {', '.join(updates)} WHERE code = {ph}", params)
    conn.close()


# ── Referral Functions ──

def add_referral(patient_id, from_facility, to_facility, reason=None, notes=None, urgency='routine'):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    conn.execute(f"INSERT INTO referrals (patient_id, from_facility, to_facility, referral_reason, referral_notes, urgency) VALUES ({ph},{ph},{ph},{ph},{ph},{ph})",
                 (patient_id, from_facility, to_facility, reason, notes, urgency))
    conn.close()


def get_referrals(patient_id=None, facility_code=None):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    sql = "SELECT r.*, p.name as patient_name FROM referrals r LEFT JOIN patients p ON r.patient_id = p.patient_id WHERE 1=1"
    args = []
    if patient_id:
        sql += f" AND r.patient_id = {ph}"
        args.append(patient_id)
    if facility_code:
        sql += f" AND (r.from_facility = {ph} OR r.to_facility = {ph})"
        args.append(facility_code)
    sql += " ORDER BY r.created_at DESC"
    cur = conn.execute(sql, args)
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_referral(ref_id, data):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    updates = [f"{k} = {ph}" for k in data]
    params = list(data.values()) + [ref_id]
    conn.execute(f"UPDATE referrals SET {', '.join(updates)} WHERE id = {ph}", params)
    conn.close()


# ── Shift Handover Functions ──

def create_handover(facility_code, shift_date, shift_type, handed_over_by, active_patients=0, high_risk_patients=0, procedures_count=0, notes=None):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    conn.execute(f"INSERT INTO shift_handovers (facility_code, shift_date, shift_type, handed_over_by, active_patients, high_risk_patients, procedures_count, notes) VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})",
                 (facility_code, shift_date, shift_type, handed_over_by, active_patients, high_risk_patients, procedures_count, notes))
    conn.close()


def get_handovers(facility_code, limit=20):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    lim_ph = "?" if not USE_POSTGRES else "%s"
    cur = conn.execute(f"SELECT * FROM shift_handovers WHERE facility_code = {ph} ORDER BY created_at DESC LIMIT {lim_ph}", (facility_code, limit))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── ICD-10 Functions ──

def seed_icd10_codes():
    """Seed common dental ICD-10 codes (K00-K14 oral diseases)."""
    codes = [
        # Disorders of tooth development (K00)
        ('K00', 'اضطرابات نمو الأسنان', 'Disorders of tooth development', 'tooth_disorders'),
        ('K00.0', 'انعدام الأسنان', 'Anodontia', 'tooth_disorders'),
        ('K00.1', 'زيادة الأسنان', 'Supernumerary teeth', 'tooth_disorders'),
        ('K00.2', 'شذوذ حجم وشكل الأسنان', 'Abnormalities of tooth size and form', 'tooth_disorders'),
        ('K00.3', 'الأسنان الملطخة', 'Mottled teeth', 'tooth_disorders'),
        ('K00.4', 'اضطرابات تكوين الأسنان', 'Disturbances in tooth formation', 'tooth_disorders'),
        ('K00.5', 'اضطرابات وراثية في بنية الأسنان', 'Hereditary disturbances in tooth structure', 'tooth_disorders'),
        ('K00.6', 'اضطرابات بزوغ الأسنان', 'Disturbances in tooth eruption', 'tooth_disorders'),
        ('K00.7', 'متلازمة بزوغ الأسنان', 'Teething syndrome', 'tooth_disorders'),
        ('K00.8', 'اضطرابات أخرى لنمو الأسنان', 'Other disorders of tooth development', 'tooth_disorders'),
        # Embedded and impacted teeth (K01)
        ('K01', 'الأسنان المطمورة', 'Embedded and impacted teeth', 'impacted_teeth'),
        ('K01.0', 'أسنان مطمورة', 'Embedded teeth', 'impacted_teeth'),
        ('K01.1', 'أسنان منطمرة', 'Impacted teeth', 'impacted_teeth'),
        # Dental caries (K02)
        ('K02', 'تسوس الأسنان', 'Dental caries', 'caries'),
        ('K02.0', 'تسوس المينا', 'Caries limited to enamel', 'caries'),
        ('K02.1', 'تسوس العاج', 'Caries of dentine', 'caries'),
        ('K02.2', 'تسوس الملاط', 'Caries of cementum', 'caries'),
        ('K02.3', 'تسوس عاجي متوقف', 'Arrested dental caries', 'caries'),
        ('K02.4', 'تسوس الأرومات', 'Odontoclasia', 'caries'),
        ('K02.5', 'تسوس مع امتداد للب', 'Caries with pulp involvement', 'caries'),
        ('K02.8', 'تسوس أسنان آخر', 'Other dental caries', 'caries'),
        ('K02.9', 'تسوس أسنان غير محدد', 'Dental caries, unspecified', 'caries'),
        # Other diseases of hard tissues (K03)
        ('K03', 'أمراض أخرى للأنسجة الصلبة للسن', 'Other diseases of hard tissues of teeth', 'hard_tissues'),
        ('K03.0', 'فرط تآكل الأسنان', 'Excessive attrition of teeth', 'hard_tissues'),
        ('K03.1', 'سحج الأسنان', 'Abrasion of teeth', 'hard_tissues'),
        ('K03.2', 'تآكل الأسنان', 'Erosion of teeth', 'hard_tissues'),
        ('K03.3', 'ارتشاف الأسنان المرضي', 'Pathological resorption of teeth', 'hard_tissues'),
        ('K03.4', 'فرط الملاط', 'Hypercementosis', 'hard_tissues'),
        ('K03.5', 'التحام الأسنان', 'Ankylosis of teeth', 'hard_tissues'),
        ('K03.6', 'تبقيع الأسنان', 'Deposits on teeth', 'hard_tissues'),
        ('K03.7', 'تغير لون الأسنان بعد البزوغ', 'Post-eruptive colour changes', 'hard_tissues'),
        ('K03.8', 'أمراض أخرى محددة', 'Other specified diseases', 'hard_tissues'),
        # Diseases of pulp and periapical tissues (K04)
        ('K04', 'أمراض اللب والنسج حول الذروية', 'Diseases of pulp and periapical tissues', 'endodontic'),
        ('K04.0', 'التهاب اللب', 'Pulpitis', 'endodontic'),
        ('K04.1', 'نخر اللب', 'Necrosis of pulp', 'endodontic'),
        ('K04.2', 'تنكس اللب', 'Pulp degeneration', 'endodontic'),
        ('K04.3', 'تشكل أسنان غير طبيعي في اللب', 'Abnormal hard tissue formation in pulp', 'endodontic'),
        ('K04.4', 'التهاب حول الذروة الحاد', 'Acute apical periodontitis', 'endodontic'),
        ('K04.5', 'التهاب حول الذروة المزمن', 'Chronic apical periodontitis', 'endodontic'),
        ('K04.6', 'خراج حول الذروة مع ناسور', 'Periapical abscess with sinus', 'endodontic'),
        ('K04.7', 'خراج حول الذروة بدون ناسور', 'Periapical abscess without sinus', 'endodontic'),
        ('K04.8', 'كيس جذري', 'Radicular cyst', 'endodontic'),
        ('K04.9', 'أمراض أخرى وغير محددة للب', 'Other and unspecified diseases of pulp', 'endodontic'),
        # Gingivitis and periodontal diseases (K05)
        ('K05', 'التهاب اللثة وأمراض دواعم السن', 'Gingivitis and periodontal diseases', 'periodontal'),
        ('K05.0', 'التهاب اللثة الحاد', 'Acute gingivitis', 'periodontal'),
        ('K05.1', 'التهاب اللثة المزمن', 'Chronic gingivitis', 'periodontal'),
        ('K05.2', 'التهاب دواعم السن الحاد', 'Acute periodontitis', 'periodontal'),
        ('K05.3', 'التهاب دواعم السن المزمن', 'Chronic periodontitis', 'periodontal'),
        ('K05.4', 'التهاب دواعم السن', 'Periodontosis', 'periodontal'),
        ('K05.5', 'أمراض دواعم سن أخرى', 'Other periodontal diseases', 'periodontal'),
        # Other disorders of gingiva (K06)
        ('K06', 'اضطرابات أخرى للثة', 'Other disorders of gingiva', 'gingival'),
        ('K06.0', 'انحسار اللثة', 'Gingival recession', 'gingival'),
        ('K06.1', 'تضخم اللثة', 'Gingival enlargement', 'gingival'),
        ('K06.2', 'آفات اللثة المرتبطة بالرضح', 'Gingival lesions due to trauma', 'gingival'),
        ('K06.8', 'اضطرابات أخرى محددة للثة', 'Other specified gingival disorders', 'gingival'),
        # Dentofacial anomalies (K07)
        ('K07', 'الشذوذات الوجهية السنية', 'Dentofacial anomalies', 'orthodontic'),
        ('K07.0', 'شذوذات حجم الفك', 'Major anomalies of jaw size', 'orthodontic'),
        ('K07.1', 'شذوذات العلاقة بين الفكين', 'Anomalies of jaw-cranial base relationship', 'orthodontic'),
        ('K07.2', 'شذوذات العلاقة بين الأقواس السنية', 'Anomalies of dental arch relationship', 'orthodontic'),
        ('K07.3', 'شذوذات وضع الأسنان', 'Anomalies of tooth position', 'orthodontic'),
        ('K07.4', 'سوء الإطباق غير محدد', 'Malocclusion, unspecified', 'orthodontic'),
        ('K07.5', 'شذوذات الوجه السنية الوظيفية', 'Functional dentofacial anomalies', 'orthodontic'),
        ('K07.6', 'اضطرابات المفصل الصدغي الفكي', 'Temporomandibular joint disorders', 'tmd'),
        ('K07.60', 'ألم المفصل الصدغي الفكي', 'TMJ pain', 'tmd'),
        ('K07.61', 'اضطراب القرص المفصلي', 'TMJ disc disorder', 'tmd'),
        ('K07.62', 'خلع المفصل الصدغي الفكي', 'TMJ dislocation', 'tmd'),
        # Other disorders of teeth (K08)
        ('K08', 'اضطرابات أخرى للأسنان', 'Other disorders of teeth', 'tooth_disorders'),
        ('K08.0', 'خلع الأسنان', 'Exfoliation of teeth', 'tooth_disorders'),
        ('K08.1', 'فقدان الأسنان بسبب الحوادث', 'Loss of teeth due to accident', 'tooth_disorders'),
        ('K08.2', 'فقدان الأسنان بسبب الخلع', 'Loss of teeth due to extraction', 'tooth_disorders'),
        ('K08.3', 'بقاء الجذور', 'Retained dental root', 'tooth_disorders'),
        ('K08.4', 'نقص الأسنان', 'Partial edentulism', 'tooth_disorders'),
        ('K08.5', 'انعدام الأسنان الكامل', 'Complete edentulism', 'tooth_disorders'),
        ('K08.8', 'اضطرابات أخرى محددة للأسنان', 'Other specified disorders of teeth', 'tooth_disorders'),
        ('K08.9', 'اضطراب أسنان غير محدد', 'Disorder of teeth, unspecified', 'tooth_disorders'),
        # Cysts of oral region (K09)
        ('K09', 'أكياس منطقة الفم', 'Cysts of oral region', 'oral_cysts'),
        ('K09.0', 'كيس سني المنشأ', 'Odontogenic cyst', 'oral_cysts'),
        ('K09.1', 'كيس غير سني المنشأ', 'Non-odontogenic cyst', 'oral_cysts'),
        ('K09.2', 'أكياس الفك الأخرى', 'Other cysts of jaw', 'oral_cysts'),
        # Other diseases of jaws (K10)
        ('K10', 'أمراض أخرى للفكين', 'Other diseases of jaws', 'jaw'),
        ('K10.0', 'اضطرابات تطور الفك', 'Developmental disorders of jaws', 'jaw'),
        ('K10.1', 'الورم الحبيبي الخلوي العملاق', 'Giant cell granuloma', 'jaw'),
        ('K10.2', 'التهاب العظم والنقي', 'Osteomyelitis of jaw', 'jaw'),
        ('K10.3', 'التهاب السمحاق', 'Periostitis of jaw', 'jaw'),
        ('K10.8', 'أمراض أخرى محددة للفكين', 'Other specified diseases of jaws', 'jaw'),
        # Diseases of salivary glands (K11)
        ('K11', 'أمراض الغدد اللعابية', 'Diseases of salivary glands', 'salivary'),
        ('K11.0', 'ضمور الغدة اللعابية', 'Atrophy of salivary gland', 'salivary'),
        ('K11.1', 'تضخم الغدة اللعابية', 'Hypertrophy of salivary gland', 'salivary'),
        ('K11.2', 'التهاب الغدة اللعابية', 'Sialoadenitis', 'salivary'),
        ('K11.3', 'خراج الغدة اللعابية', 'Abscess of salivary gland', 'salivary'),
        ('K11.4', 'ناسور الغدة اللعابية', 'Fistula of salivary gland', 'salivary'),
        ('K11.5', 'تحصيات الغدة اللعابية', 'Sialolithiasis', 'salivary'),
        ('K11.6', 'قيلة لعابية', 'Mucocele of salivary gland', 'salivary'),
        ('K11.7', 'اضطرابات إفراز اللعاب', 'Disturbances of salivary secretion', 'salivary'),
        # Stomatitis and related lesions (K12)
        ('K12', 'التهاب الفم والآفات ذات الصلة', 'Stomatitis and related lesions', 'oral_mucosa'),
        ('K12.0', 'تقرحات الفم المتكررة', 'Recurrent oral aphthae', 'oral_mucosa'),
        ('K12.1', 'التهاب الفم الآخر', 'Other forms of stomatitis', 'oral_mucosa'),
        ('K12.2', 'التهاب النسيج الخلوي', 'Cellulitis of mouth', 'oral_mucosa'),
        ('K12.3', 'الطلاوة الفموية', 'Oral leukoplakia', 'oral_mucosa'),
        ('K12.4', 'الحزاز المسطح الفموي', 'Oral lichen planus', 'oral_mucosa'),
        # Other diseases of lip and oral mucosa (K13)
        ('K13', 'أمراض أخرى للشفة والغشاء المخاطي للفم', 'Other diseases of lip and oral mucosa', 'lip_mucosa'),
        ('K13.0', 'أمراض الشفة', 'Diseases of lips', 'lip_mucosa'),
        ('K13.1', 'رضح الغشاء المخاطي للفم', 'Trauma of oral mucosa', 'lip_mucosa'),
        ('K13.2', 'الطلاوة المشعرة', 'Hairy leukoplakia', 'lip_mucosa'),
        ('K13.3', 'الطلاوة غير النمطية', 'Erythroplakia', 'lip_mucosa'),
        ('K13.4', 'الورم الحبيبي القيحي', 'Granuloma of oral mucosa', 'lip_mucosa'),
        ('K13.5', 'تليف تحت مخاطي الفم', 'Oral submucous fibrosis', 'lip_mucosa'),
        # Diseases of tongue (K14)
        ('K14', 'أمراض اللسان', 'Diseases of tongue', 'tongue'),
        ('K14.0', 'التهاب اللسان', 'Glossitis', 'tongue'),
        ('K14.1', 'اللسان الجغرافي', 'Geographic tongue', 'tongue'),
        ('K14.2', 'التهاب اللسان المعيني', 'Median rhomboid glossitis', 'tongue'),
        ('K14.3', 'تضخم الحليمات اللسانية', 'Hypertrophy of tongue papillae', 'tongue'),
        ('K14.4', 'ضمور الحليمات اللسانية', 'Atrophy of tongue papillae', 'tongue'),
        ('K14.5', 'اللسان المشقق', 'Plicated tongue', 'tongue'),
        ('K14.6', 'ألم اللسان', 'Glossodynia', 'tongue'),
        ('K14.8', 'أمراض أخرى محددة للسان', 'Other specified diseases of tongue', 'tongue'),
        # Trauma / fractures
        ('S02.4', 'كسور الأسنان', 'Fractures of teeth', 'trauma'),
        ('S02.5', 'كسر السنخ السني', 'Fracture of tooth alveolar process', 'trauma'),
        ('S02.6', 'كسر الفك السفلي', 'Fracture of mandible', 'trauma'),
        ('S02.8', 'كسور الوجه الأخرى', 'Other facial fractures', 'trauma'),
        # Encounter codes
        ('Z01.2', 'فحص الأسنان الروتيني', 'Dental examination', 'encounter'),
        ('Z96.5', 'وجود زرعات سنية', 'Presence of dental implant', 'encounter'),
        ('Z98.8', 'حالة بعد جراحة أسنان', 'Post dental surgery state', 'encounter'),
    ]
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    for code, ar, en, cat in codes:
        try:
            conn.execute(f"INSERT OR IGNORE INTO icd10_codes (code, title_ar, title_en, category) VALUES ({ph},{ph},{ph},{ph})",
                         (code, ar, en, cat))
        except Exception:
            pass
    conn.close()


def search_icd10(query='', category=None):
    conn = get_conn()
    ph = "%s" if USE_POSTGRES else "?"
    sql = "SELECT * FROM icd10_codes WHERE (code LIKE ? OR title_ar LIKE ? OR title_en LIKE ?)"
    args = [f'%{query}%', f'%{query}%', f'%{query}%']
    if category:
        sql += " AND category = ?"
        args.append(category)
    sql += " ORDER BY code LIMIT 30"
    if USE_POSTGRES:
        sql = sql.replace('?', '%s')
        for i in range(len(args)):
            if isinstance(args[i], str) and '%' in args[i]:
                pass
    cur = conn.execute(sql, args)
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def ensure_admin():
    """Create default admin if no users exist."""
    conn = get_conn()
    cur = conn.execute("SELECT COUNT(*) FROM users")
    count = _val(cur)
    if count == 0:
        from passlib.context import CryptContext
        ctx = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
        conn.execute(
            "INSERT INTO users (username, hashed_password, role, approved) VALUES (?,?,?,?)" if not USE_POSTGRES else
            "INSERT INTO users (username, hashed_password, role, approved) VALUES (%s,%s,%s,%s)",
            ("admin", ctx.hash("admin123"), "admin", 1)
        )
    conn.close()


# ── Follow-ups ──

def add_follow_up(patient_id, follow_up_date, type_="routine", notes=None):
    conn = get_conn()
    if USE_POSTGRES:
        conn.execute("INSERT INTO follow_ups (patient_id, follow_up_date, type, notes) VALUES (%s,%s,%s,%s)",
                     (patient_id, follow_up_date, type_, notes))
    else:
        conn.execute("INSERT INTO follow_ups (patient_id, follow_up_date, type, notes) VALUES (?,?,?,?)",
                     (patient_id, follow_up_date, type_, notes))
    conn.close()


def get_follow_ups(patient_id, status=None):
    conn = get_conn()
    sql = "SELECT * FROM follow_ups WHERE patient_id = ?" if not USE_POSTGRES else "SELECT * FROM follow_ups WHERE patient_id = %s"
    args = [patient_id]
    if status:
        sql += " AND status = ?" if not USE_POSTGRES else " AND status = %s"
        args.append(status)
    sql += " ORDER BY follow_up_date DESC"
    cur = conn.execute(sql, args)
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_follow_up(fu_id, data):
    if not data:
        return
    conn = get_conn()
    set_clause = ", ".join([f"{k} = ?" for k in data])
    conn.execute(f"UPDATE follow_ups SET {set_clause} WHERE id = ?", (*data.values(), fu_id))
    conn.close()


def get_pending_follow_ups(limit=10):
    conn = get_conn()
    cur = conn.execute(
        "SELECT fu.*, p.name as patient_name FROM follow_ups fu LEFT JOIN patients p ON fu.patient_id = p.patient_id "
        "WHERE fu.status = 'pending' AND fu.follow_up_date <= date('now','+7 days') ORDER BY fu.follow_up_date LIMIT ?" if not USE_POSTGRES else
        "SELECT fu.*, p.name as patient_name FROM follow_ups fu LEFT JOIN patients p ON fu.patient_id = p.patient_id "
        "WHERE fu.status = 'pending' AND fu.follow_up_date <= CURRENT_DATE + INTERVAL '7 days' ORDER BY fu.follow_up_date LIMIT %s",
        (limit,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Patient Timeline ──

def get_patient_timeline(patient_id):
    conn = get_conn()
    events = []
    for r in conn.execute("SELECT 'exam' as ev_type, exam_date as ev_date, exam_type||' exam' as title, notes as description FROM dental_exams WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'exam' as ev_type, exam_date as ev_date, exam_type||' exam' as title, notes as description FROM dental_exams WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'surgery' as ev_type, surgery_date as ev_date, surgery_type||' - '||tooth_number as title, postop_notes as description FROM dental_surgeries WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'surgery' as ev_type, surgery_date as ev_date, surgery_type||' - '||tooth_number as title, postop_notes as description FROM dental_surgeries WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'xray' as ev_type, xray_date as ev_date, xray_type||' xray' as title, findings as description FROM dental_xrays WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'xray' as ev_type, xray_date as ev_date, xray_type||' xray' as title, findings as description FROM dental_xrays WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'treatment_plan' as ev_type, plan_date as ev_date, 'Treatment: '||procedure as title, diagnosis as description FROM treatment_plans WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'treatment_plan' as ev_type, plan_date as ev_date, 'Treatment: '||procedure as title, diagnosis as description FROM treatment_plans WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'periodontal' as ev_type, chart_date as ev_date, 'Periodontal chart' as title, 'Tooth '||tooth_number||' '||site as description FROM periodontal_charts WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'periodontal' as ev_type, chart_date as ev_date, 'Periodontal chart' as title, 'Tooth '||tooth_number||' '||site as description FROM periodontal_charts WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'lab' as ev_type, test_date as ev_date, test_type as title, result||' ('||normal_range||')' as description FROM investigations WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'lab' as ev_type, test_date as ev_date, test_type as title, result||' ('||normal_range||')' as description FROM investigations WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'follow_up' as ev_type, follow_up_date as ev_date, type||' follow-up' as title, notes as description FROM follow_ups WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'follow_up' as ev_type, follow_up_date as ev_date, type||' follow-up' as title, notes as description FROM follow_ups WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    for r in conn.execute("SELECT 'admission' as ev_type, admission_date as ev_date, 'Admission' as title, admission_reason as description FROM admissions WHERE patient_id = ?" if not USE_POSTGRES else
                          "SELECT 'admission' as ev_type, admission_date as ev_date, 'Admission' as title, admission_reason as description FROM admissions WHERE patient_id = %s", (patient_id,)):
        events.append(dict(r))
    conn.close()
    events.sort(key=lambda e: (e.get("ev_date") or "", e.get("ev_type", "")), reverse=True)
    return events
