"""Import every model so Base.metadata is complete (Alembic, tests)."""

from app.models.assistant import (  # noqa: F401
    AssistantConversation,
    AssistantMessage,
    DocumentChunk,
)
from app.models.auth import (  # noqa: F401
    AuditLog,
    AuthSession,
    Invitation,
    Membership,
    Organization,
    RefreshToken,
    Role,
    User,
)
from app.models.boq import BoqDocument, BoqItem  # noqa: F401
from app.models.compliance import ComplianceDocument, ComplianceVerification  # noqa: F401
from app.models.costing import (  # noqa: F401
    CostCalculation,
    CostEstimate,
    RateAdjustment,
    RateItem,
    RateSchedule,
)
from app.models.design import DesignRecord, DesignRevision  # noqa: F401
from app.models.documents import (  # noqa: F401
    DocumentFolder,
    DocumentVersion,
    Letter,
    ProjectDocument,
)
from app.models.execution import ExecutionPlan, ExecutionRecord  # noqa: F401
from app.models.field import (  # noqa: F401
    FieldAssignment,
    FieldPhoto,
    FieldSubmission,
    FieldSyncOp,
    SiteDecision,
)
from app.models.geo import (  # noqa: F401
    AdministrativeBoundary,
    CandidateSite,
    Dataset,
    DatasetVersion,
    DrainageLine,
    DrainageNode,
    EnvironmentalFeature,
    HazardZone,
    LandParcel,
    ProjectVersion,
    Structure,
    Survey,
    TerrainProduct,
    Watershed,
    WatershedLink,
)
from app.models.hydro import AnalysisResult, RainfallObservation  # noqa: F401
from app.models.ingest import IngestJob  # noqa: F401
from app.models.ml import RankingModel, SiteOutcome  # noqa: F401
from app.models.permits import PermitCase, PermitEvent, PermitEvidence, PermitReminder  # noqa: F401,E501
from app.models.processing import ProcessingJob  # noqa: F401
from app.models.project import Project, ProjectMember  # noqa: F401
from app.models.reports import DprReport, DprVersion  # noqa: F401
from app.models.rules import RuleSet  # noqa: F401
from app.models.scenarios import HydraulicImport  # noqa: F401
from app.models.subsurface import GroundwaterObservation, InfiltrationObservation  # noqa: F401,E501
