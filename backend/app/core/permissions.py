"""Role → permission mapping. The single source of truth for RBAC.

Permissions are checked against the role a user holds *in the relevant scope*:
- organization endpoints: the user's membership role in that organization;
- project endpoints: the user's project role (see app/api/deps.py: project_role).
"""

import enum

from app.models.auth import Role


class Permission(enum.StrEnum):
    ORG_MANAGE = "org:manage"
    USERS_INVITE = "users:invite"
    USERS_MANAGE = "users:manage"
    AUDIT_READ = "audit:read"
    PROJECT_CREATE = "project:create"
    PROJECT_READ = "project:read"
    PROJECT_UPDATE = "project:update"
    PROJECT_MANAGE_MEMBERS = "project:manage_members"
    PROJECT_VERSION = "project:version"
    GEODATA_WRITE = "geodata:write"
    DATASET_READ = "dataset:read"
    # Restricted data (e.g. cadastral records) is withheld from field roles.
    DATASET_READ_RESTRICTED = "dataset:read_restricted"
    DATASET_IMPORT = "dataset:import"
    SITE_WRITE = "site:write"
    STRUCTURE_WRITE = "structure:write"
    SURVEY_SUBMIT = "survey:submit"
    SURVEY_VERIFY = "survey:verify"
    # M12+: engineering rules, verified outcomes, restricted land-owner details
    RULES_EDIT = "rules:edit"
    RULES_REVIEW = "rules:review"
    OUTCOME_RECORD = "outcome:record"
    LAND_PII_READ = "land:pii_read"
    # M18: record officer verification of permission requirements
    COMPLIANCE_VERIFY = "compliance:verify"
    # M20: review conceptual designs (a different engineer from the author)
    DESIGN_REVIEW = "design:review"
    # M26: import rate schedules / quotations, and verify them (a different person)
    RATES_MANAGE = "rates:manage"
    RATES_VERIFY = "rates:verify"
    # M29/M30: upload project documents; draft letters; authorise letters for dispatch
    DOCUMENT_UPLOAD = "document:upload"
    LETTER_DRAFT = "letter:draft"
    LETTER_AUTHORIZE = "letter:authorize"
    # M31: run permission cases (prepare, record submissions / objections / decisions);
    # internal review of a case before submission (a different person from the preparer)
    PERMIT_MANAGE = "permit:manage"
    PERMIT_REVIEW = "permit:review"
    # M32: compile preliminary DPRs; review and approve them for circulation
    REPORT_DRAFT = "report:draft"
    REPORT_APPROVE = "report:approve"
    # M35: assign field visits; accept / reject / request reassessment of sites after a visit
    FIELD_ASSIGN = "field:assign"
    FIELD_DECIDE = "field:decide"


P = Permission

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMINISTRATOR: frozenset(Permission),
    Role.DISTRICT_OFFICER: frozenset({
        P.USERS_INVITE, P.AUDIT_READ, P.PROJECT_CREATE, P.PROJECT_READ, P.PROJECT_UPDATE,
        P.PROJECT_MANAGE_MEMBERS, P.PROJECT_VERSION, P.DATASET_READ, P.DATASET_READ_RESTRICTED,
        P.SURVEY_VERIFY, P.RULES_REVIEW, P.OUTCOME_RECORD, P.LAND_PII_READ,
        P.COMPLIANCE_VERIFY, P.RATES_MANAGE, P.RATES_VERIFY, P.DOCUMENT_UPLOAD,
        P.LETTER_DRAFT, P.LETTER_AUTHORIZE, P.PERMIT_MANAGE, P.PERMIT_REVIEW,
        P.REPORT_DRAFT, P.REPORT_APPROVE, P.FIELD_ASSIGN, P.FIELD_DECIDE,
    }),
    Role.CIVIL_ENGINEER: frozenset({
        P.PROJECT_READ, P.DATASET_READ, P.DATASET_READ_RESTRICTED, P.SITE_WRITE,
        P.STRUCTURE_WRITE, P.PROJECT_VERSION, P.SURVEY_VERIFY, P.RULES_EDIT, P.RULES_REVIEW,
        P.OUTCOME_RECORD, P.DESIGN_REVIEW, P.RATES_MANAGE, P.DOCUMENT_UPLOAD, P.LETTER_DRAFT,
        P.PERMIT_MANAGE, P.PERMIT_REVIEW, P.REPORT_DRAFT, P.FIELD_ASSIGN, P.SURVEY_SUBMIT,
    }),
    Role.GIS_ANALYST: frozenset({
        P.PROJECT_READ, P.DATASET_READ, P.DATASET_READ_RESTRICTED, P.DATASET_IMPORT,
        P.GEODATA_WRITE, P.SITE_WRITE, P.PROJECT_VERSION, P.DOCUMENT_UPLOAD,
    }),
    Role.FIELD_SURVEYOR: frozenset({P.PROJECT_READ, P.DATASET_READ, P.SURVEY_SUBMIT,
                                   P.DOCUMENT_UPLOAD}),
}

# Which roles each role may grant through invitations or membership changes.
GRANTABLE_ROLES: dict[Role, frozenset[Role]] = {
    Role.ADMINISTRATOR: frozenset(Role),
    Role.DISTRICT_OFFICER: frozenset(
        {Role.CIVIL_ENGINEER, Role.GIS_ANALYST, Role.FIELD_SURVEYOR}
    ),
}

ROLE_LABELS: dict[Role, str] = {
    Role.ADMINISTRATOR: "Administrator",
    Role.DISTRICT_OFFICER: "District Officer",
    Role.CIVIL_ENGINEER: "Civil Engineer",
    Role.GIS_ANALYST: "GIS Analyst",
    Role.FIELD_SURVEYOR: "Field Surveyor",
}

# Organization roles that oversee every project of their organization without being
# added to each one.
OVERSIGHT_ROLES = frozenset({Role.ADMINISTRATOR, Role.DISTRICT_OFFICER})


def has_permission(role: Role | None, permission: Permission) -> bool:
    return role is not None and permission in ROLE_PERMISSIONS[role]


def can_grant(granter: Role | None, role: Role) -> bool:
    return granter is not None and role in GRANTABLE_ROLES.get(granter, frozenset())
