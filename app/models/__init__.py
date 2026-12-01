"""ORM 모델. db/schema.sql을 따른다 (정본은 SQL). 모든 모델을 import해 Base.metadata에 등록한다."""

from app.models.batch_record import (
    BatchRecord,
    BrMaterialUsage,
    BrStep,
    BrStepEquipment,
    BrTabletingLog,
    BrTabletingSummary,
)
from app.models.incident import (
    CapaAction,
    CapaPlan,
    CompletionReport,
    IncidentLoss,
    IncidentReport,
    RcaDataSource,
    RcaHypothesis,
    RcaReport,
    RcaRootCause,
)
from app.models.manufacturing_order import ManufacturingOrder, MoMaterial, MoStep
from app.models.master import Campaign, Equipment, Material, People, Process, Product
from app.models.product_standard import ProductStandard, PsFormula, PsProcessStep, PsStepEquipment
from app.models.quality import (
    BrFpResult,
    BrIpcResult,
    FpTestItem,
    IpcItem,
    MaterialLot,
    MaterialLotTestResult,
    MaterialTestItem,
)

__all__ = [
    "BatchRecord",
    "BrFpResult",
    "BrIpcResult",
    "BrMaterialUsage",
    "BrStep",
    "BrStepEquipment",
    "BrTabletingLog",
    "BrTabletingSummary",
    "Campaign",
    "CapaAction",
    "CapaPlan",
    "CompletionReport",
    "Equipment",
    "FpTestItem",
    "IncidentLoss",
    "IncidentReport",
    "IpcItem",
    "ManufacturingOrder",
    "Material",
    "MaterialLot",
    "MaterialLotTestResult",
    "MaterialTestItem",
    "MoMaterial",
    "MoStep",
    "People",
    "Process",
    "Product",
    "ProductStandard",
    "PsFormula",
    "PsProcessStep",
    "PsStepEquipment",
    "RcaDataSource",
    "RcaHypothesis",
    "RcaReport",
    "RcaRootCause",
]
