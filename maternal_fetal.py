# Dental Examination Data Collection Layer

import os
import json
import glob
import pandas as pd
import numpy as np
from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, asdict


@dataclass
class DentalExamData:
    patient_id: str
    age: int
    plaque_index: float
    gingival_index: float
    bleeding_on_probing: int
    pocket_depth_max: float
    pocket_depth_mean: float
    mobility_grade: int
    decayed_teeth: int
    missing_teeth: int
    filled_teeth: int
    dmft_score: int
    calculus_index: float
    halitosis_score: int = 0
    mucosal_lesions: str = ""
    occlusion_type: str = ""
    bruxism: bool = False
    tmj_pain: bool = False
    smoking_status: int = 0
    diabetes: bool = False
    hypertension: bool = False
    last_dental_visit_months: int = 12
    fluoride_use: bool = False
    frequency_brushing: int = 2
    sugar_intake_frequency: int = 0
    notes: str = ""
    recorded_at: Optional[str] = None

    def __post_init__(self):
        if self.recorded_at is None:
            self.recorded_at = datetime.now().isoformat()


@dataclass
class DentalSurgeryData:
    patient_id: str
    surgery_type: str
    tooth_number: str
    tooth_location: str
    bone_quality: str
    oral_hygiene: str
    diabetes: bool = False
    hypertension: bool = False
    smoking_status: int = 0
    prior_dental_surgery: bool = False
    bleeding_disorder: bool = False
    medication_anticoagulant: bool = False
    immune_compromised: bool = False
    anesthesia_type: str = "local"
    complications: str = ""
    outcome: str = ""
    healing_status: str = ""
    notes: str = ""
    performed_at: Optional[str] = None
    recorded_at: Optional[str] = None

    def __post_init__(self):
        if self.recorded_at is None:
            self.recorded_at = datetime.now().isoformat()


@dataclass
class DentalXrayData:
    patient_id: str
    xray_type: str
    tooth_number: str = ""
    panoramic: bool = False
    periapical: bool = False
    bitewing: bool = False
    cbct: bool = False
    caries_detected: str = ""
    bone_loss_level: str = ""
    periapical_pathology: str = ""
    impaction: str = ""
    root_fracture: str = ""
    sinus_involvement: bool = False
    implant_fixture_count: int = 0
    findings: str = ""
    notes: str = ""
    recorded_at: Optional[str] = None

    def __post_init__(self):
        if self.recorded_at is None:
            self.recorded_at = datetime.now().isoformat()


@dataclass
class TreatmentPlanData:
    patient_id: str
    procedure_codes: str
    tooth_numbers: str
    description: str
    urgency: str = "routine"
    estimated_cost: float = 0.0
    insurance_coverage: float = 0.0
    phases: str = ""
    duration_weeks: int = 0
    specialists_required: str = ""
    medications_prescribed: str = ""
    follow_up_interval_days: int = 0
    patient_consent: bool = False
    notes: str = ""
    created_at: Optional[str] = None

    def __post_init__(self):
        if self.created_at is None:
            self.created_at = datetime.now().isoformat()


@dataclass
class PeriodontalChartData:
    patient_id: str
    probing_depth_mm: str
    recession_mm: str
    bleeding_sites: str
    furcation_involvement: str
    mobility_grade: str
    plaque_score: float = 0.0
    gingival_index_score: float = 0.0
    clinical_attachment_loss: str = ""
    suppuration: str = ""
    perio_case_type: str = ""
    diagnosis: str = ""
    notes: str = ""
    recorded_at: Optional[str] = None

    def __post_init__(self):
        if self.recorded_at is None:
            self.recorded_at = datetime.now().isoformat()


class DataCollector:
    def __init__(self, base_dir: str = "data"):
        self.base_dir = base_dir
        os.makedirs(f"{base_dir}/exams", exist_ok=True)
        os.makedirs(f"{base_dir}/surgeries", exist_ok=True)
        os.makedirs(f"{base_dir}/xrays", exist_ok=True)
        os.makedirs(f"{base_dir}/treatment_plans", exist_ok=True)
        os.makedirs(f"{base_dir}/periodontal", exist_ok=True)

    def save_exam(self, data: DentalExamData) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = f"{self.base_dir}/exams/exam_{data.patient_id}_{ts}.json"
        with open(path, 'w') as f:
            json.dump(asdict(data), f, default=str, indent=2)
        return path

    def save_surgery(self, data: DentalSurgeryData) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = f"{self.base_dir}/surgeries/surgery_{data.patient_id}_{ts}.json"
        with open(path, 'w') as f:
            json.dump(asdict(data), f, default=str, indent=2)
        return path

    def save_xray(self, data: DentalXrayData) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = f"{self.base_dir}/xrays/xray_{data.patient_id}_{ts}.json"
        with open(path, 'w') as f:
            json.dump(asdict(data), f, default=str, indent=2)
        return path

    def save_treatment_plan(self, data: TreatmentPlanData) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = f"{self.base_dir}/treatment_plans/tp_{data.patient_id}_{ts}.json"
        with open(path, 'w') as f:
            json.dump(asdict(data), f, default=str, indent=2)
        return path

    def save_periodontal(self, data: PeriodontalChartData) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = f"{self.base_dir}/periodontal/perio_{data.patient_id}_{ts}.json"
        with open(path, 'w') as f:
            json.dump(asdict(data), f, default=str, indent=2)
        return path

    def get_patient_exams(self, patient_id: str) -> pd.DataFrame:
        records = []
        for f in glob.glob(f"{self.base_dir}/exams/exam_{patient_id}_*.json"):
            with open(f) as fp:
                records.append(json.load(fp))
        return pd.DataFrame(records) if records else pd.DataFrame()

    def get_patient_surgeries(self, patient_id: str) -> pd.DataFrame:
        records = []
        for f in glob.glob(f"{self.base_dir}/surgeries/surgery_{patient_id}_*.json"):
            with open(f) as fp:
                records.append(json.load(fp))
        return pd.DataFrame(records) if records else pd.DataFrame()

    def get_patient_xrays(self, patient_id: str) -> pd.DataFrame:
        records = []
        for f in glob.glob(f"{self.base_dir}/xrays/xray_{patient_id}_*.json"):
            with open(f) as fp:
                records.append(json.load(fp))
        return pd.DataFrame(records) if records else pd.DataFrame()

    def get_patient_treatment_plans(self, patient_id: str) -> pd.DataFrame:
        records = []
        for f in glob.glob(f"{self.base_dir}/treatment_plans/tp_{patient_id}_*.json"):
            with open(f) as fp:
                records.append(json.load(fp))
        return pd.DataFrame(records) if records else pd.DataFrame()

    def get_patient_periodontal(self, patient_id: str) -> pd.DataFrame:
        records = []
        for f in glob.glob(f"{self.base_dir}/periodontal/perio_{patient_id}_*.json"):
            with open(f) as fp:
                records.append(json.load(fp))
        return pd.DataFrame(records) if records else pd.DataFrame()
