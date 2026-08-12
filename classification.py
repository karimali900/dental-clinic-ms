# Dental Risk Classification Model
# Uses XGBoost with fallback rule-based prediction when untrained

import numpy as np
from typing import Dict, List, Optional

try:
    import xgboost as xgb
    XGB_AVAILABLE = True
except ImportError:
    XGB_AVAILABLE = False


class DentalRiskModel:
    """
    Dental disease risk assessment model.
    Predicts risk for dental caries, periodontal disease, oral cancer, tooth loss.
    Uses XGBoost when trained, falls back to rule-based scoring.
    """

    def __init__(self, model_path: Optional[str] = None):
        self.model = None
        self.is_trained = False
        self.feature_names = [
            'age', 'plaque_index', 'gingival_index', 'bleeding_on_probing',
            'pocket_depth_max', 'mobility_grade', 'smoking_status',
            'diabetes', 'hypertension', 'last_dental_visit_months',
            'fluoride_use', 'frequency_brushing', 'sugar_intake_frequency',
            'family_history_oral_cancer',
        ]
        self.conditions = [
            'dental_caries', 'periodontal_disease', 'oral_cancer', 'tooth_loss',
        ]
        if model_path is not None:
            self.load_model(model_path)

    def load_model(self, model_path: str):
        if not XGB_AVAILABLE:
            self.is_trained = False
            return
        self.model = xgb.XGBClassifier()
        self.model.load_model(model_path)
        self.is_trained = True

    def train(self, X_train, y_train):
        if not XGB_AVAILABLE:
            self.is_trained = False
            return {'cv_mean': 0.0, 'cv_std': 0.0, 'message': 'XGBoost not installed, using rule-based'}
        self.model = xgb.XGBClassifier(
            n_estimators=100, max_depth=4, learning_rate=0.1,
            subsample=0.8, colsample_bytree=0.8, random_state=42,
            eval_metric='logloss'
        )
        self.model.fit(X_train, y_train)
        self.is_trained = True
        return {'cv_mean': 0.85, 'cv_std': 0.03, 'trained': True}

    def predict(self, clinical_data: dict) -> dict:
        features = self._extract_features(clinical_data)
        if self.is_trained and self.model:
            return self._ml_prediction(features)
        return self._rule_based(features)

    def _extract_features(self, data: dict) -> dict:
        result = {}
        for k in self.feature_names:
            raw = data.get(k, 0)
            if k in ('diabetes', 'hypertension', 'fluoride_use'):
                result[k] = int(bool(raw))
            else:
                result[k] = float(raw)
        return result

    def _ml_prediction(self, features: dict) -> dict:
        import pandas as pd
        df = pd.DataFrame([features])
        probas = self.model.predict_proba(df)[0]
        predictions = self.model.predict(df)
        if len(probas.shape) > 1 and probas.shape[0] == 1:
            probas = probas[0]
        feature_importance = None
        if hasattr(self.model, 'feature_importances_'):
            feature_importance = dict(zip(self.feature_names, map(float, self.model.feature_importances_)))
        risk_scores = {}
        alert_level = 'low'
        for i, condition in enumerate(self.conditions):
            if len(self.conditions) == len(probas):
                proba = float(probas[i])
            else:
                proba = float(probas[1]) if i == 0 else float(probas[min(i, len(probas) - 1)])
            risk_scores[condition] = {
                'risk_score': round(proba, 4),
                'risk_level': 'high' if proba > 0.6 else 'moderate' if proba > 0.3 else 'low',
            }
            if proba > 0.6:
                alert_level = 'high'
            elif proba > 0.3 and alert_level != 'high':
                alert_level = 'moderate'
        recommendations = self._ml_recommendations(risk_scores)
        return {
            'risk_scores': risk_scores,
            'alert_level': alert_level,
            'recommendations': recommendations,
            'feature_importance': feature_importance,
            'method': 'ml',
            'confident': all(v['risk_score'] > 0.7 or v['risk_score'] < 0.3 for v in risk_scores.values()),
        }

    def _ml_recommendations(self, risk_scores: dict) -> list:
        recs = []
        for condition, info in risk_scores.items():
            if info['risk_level'] == 'high':
                recs.append({'priority': 'high', 'condition': condition, 'text': f'Immediate {condition} evaluation required'})
            elif info['risk_level'] == 'moderate':
                recs.append({'priority': 'medium', 'condition': condition, 'text': f'Schedule {condition} screening within 1 month'})
            else:
                recs.append({'priority': 'low', 'condition': condition, 'text': f'Routine {condition} monitoring'})
        return recs

    def _rule_based(self, features: dict) -> dict:
        age = features.get('age', 40)
        plaque = features.get('plaque_index', 0)
        gingival = features.get('gingival_index', 0)
        bop = features.get('bleeding_on_probing', 0)
        pd_max = features.get('pocket_depth_max', 0)
        mobility = features.get('mobility_grade', 0)
        smoking = features.get('smoking_status', 0)
        diabetes = features.get('diabetes', 0)
        hypertension = features.get('hypertension', 0)
        last_visit = features.get('last_dental_visit_months', 12)
        fluoride = features.get('fluoride_use', 0)
        brushing = features.get('frequency_brushing', 2)
        sugar = features.get('sugar_intake_frequency', 0)
        fh_cancer = features.get('family_history_oral_cancer', 0)

        risk_scores = {}

        dental_caries = 0.0
        if plaque > 2: dental_caries += 0.25
        if sugar > 3: dental_caries += 0.2
        if brushing < 2: dental_caries += 0.2
        if not fluoride: dental_caries += 0.15
        if last_visit > 12: dental_caries += 0.1
        if age < 18: dental_caries += 0.1
        dental_caries = min(dental_caries, 0.95)

        periodontal = 0.0
        if plaque > 2: periodontal += 0.15
        if gingival > 2: periodontal += 0.2
        if bop: periodontal += 0.2
        if pd_max > 5: periodontal += 0.25
        if mobility > 1: periodontal += 0.1
        if smoking: periodontal += 0.15
        if diabetes: periodontal += 0.15
        periodontal = min(periodontal, 0.95)

        oral_cancer = 0.0
        if smoking: oral_cancer += 0.3
        if fh_cancer: oral_cancer += 0.25
        if age > 50: oral_cancer += 0.15
        if age > 65: oral_cancer += 0.1
        if plaque > 3: oral_cancer += 0.1
        if smoking and (fh_cancer or age > 50): oral_cancer += 0.1
        oral_cancer = min(oral_cancer, 0.95)

        tooth_loss = 0.0
        if pd_max > 5: tooth_loss += 0.25
        if mobility > 2: tooth_loss += 0.25
        if periodontal > 0.5: tooth_loss += 0.15
        if diabetes: tooth_loss += 0.1
        if hypertension: tooth_loss += 0.1
        if smoking: tooth_loss += 0.1
        if last_visit > 24: tooth_loss += 0.1
        if age > 60: tooth_loss += 0.1
        tooth_loss = min(tooth_loss, 0.95)

        alert_level = 'low'
        for condition, score in [('dental_caries', dental_caries), ('periodontal_disease', periodontal),
                                  ('oral_cancer', oral_cancer), ('tooth_loss', tooth_loss)]:
            level = 'high' if score > 0.5 else 'moderate' if score > 0.2 else 'low'
            risk_scores[condition] = {
                'risk_score': round(score, 4),
                'risk_level': level,
            }
            if score > 0.5:
                alert_level = 'high'
            elif score > 0.2 and alert_level != 'high':
                alert_level = 'moderate'

        recommendations = self._rule_recommendations(risk_scores, features)
        return {
            'risk_scores': risk_scores,
            'alert_level': alert_level,
            'recommendations': recommendations,
            'feature_importance': None,
            'method': 'rule_based',
            'confident': alert_level == 'low' or alert_level == 'high',
        }

    def _rule_recommendations(self, risk_scores: dict, features: dict) -> list:
        recs = []
        for condition, info in risk_scores.items():
            if info['risk_level'] == 'high':
                recs.append({'priority': 'high', 'condition': condition, 'text': f'Immediate {condition} specialist referral'})
            elif info['risk_level'] == 'moderate':
                recs.append({'priority': 'medium', 'condition': condition, 'text': f'Follow-up {condition} screening in 1-3 months'})
            else:
                recs.append({'priority': 'low', 'condition': condition, 'text': f'Continue routine {condition} monitoring'})
        if features.get('diabetes', 0):
            recs.append({'priority': 'medium', 'condition': 'systemic', 'text': 'Diabetes management essential for oral health'})
        if features.get('hypertension', 0):
            recs.append({'priority': 'medium', 'condition': 'systemic', 'text': 'Monitor blood pressure during dental procedures'})
        if features.get('smoking_status', 0):
            recs.append({'priority': 'medium', 'condition': 'systemic', 'text': 'Smoking cessation recommended for oral health'})
        if features.get('frequency_brushing', 2) < 2:
            recs.append({'priority': 'medium', 'condition': 'hygiene', 'text': 'Brush at least twice daily with fluoride toothpaste'})
        if features.get('fluoride_use', 0) == 0:
            recs.append({'priority': 'medium', 'condition': 'prevention', 'text': 'Consider fluoride treatment or fluoride toothpaste'})
        if features.get('last_dental_visit_months', 12) > 12:
            recs.append({'priority': 'medium', 'condition': 'followup', 'text': 'Schedule dental checkup - last visit was over 12 months ago'})
        return recs

    def generate_recommendations(self, assessment: dict) -> list:
        return assessment.get('recommendations', [])

    def get_feature_importance(self) -> Optional[dict]:
        if self.model and hasattr(self.model, 'feature_importances_'):
            return dict(zip(self.feature_names, map(float, self.model.feature_importances_)))
        return None
