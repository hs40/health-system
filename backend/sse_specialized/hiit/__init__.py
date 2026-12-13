"""S3 HIIT 与有氧专项引擎导出。"""

from sse_specialized.hiit.ergometer_adapters import (
    home_no_equipment_hiit,
    pool_css_session_adapter,
    power_bike_session_adapter,
    power_bike_torque_ratio,
    rower_taper_workout,
    skierg_session_adapter,
    treadmill_session_adapter,
)
from sse_specialized.hiit.prescription_tree import prescribe_hiit_session
from sse_specialized.hiit.profiling import (
    calc_asr_apr_target,
    calc_cs_cp_model,
    calc_ift_distance,
    calc_mas_map,
    calc_swimming_css,
)
from sse_specialized.hiit.schemas import (
    HIITModality,
    HIITPhysioProfile,
    HIITPrescriptionRequest,
    HIITSessionPrescription,
    HIITType,
    HIITWeapon,
)

__all__ = [
    "HIITModality",
    "HIITPhysioProfile",
    "HIITPrescriptionRequest",
    "HIITSessionPrescription",
    "HIITType",
    "HIITWeapon",
    "calc_asr_apr_target",
    "calc_cs_cp_model",
    "calc_ift_distance",
    "calc_mas_map",
    "calc_swimming_css",
    "home_no_equipment_hiit",
    "pool_css_session_adapter",
    "power_bike_session_adapter",
    "power_bike_torque_ratio",
    "prescribe_hiit_session",
    "rower_taper_workout",
    "skierg_session_adapter",
    "treadmill_session_adapter",
]
