"""HTTP request models kept separate from application dataclasses."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SourceInspectRequest(StrictModel):
    path: str


class DocumentInspectRequest(StrictModel):
    path: str


class DocumentPreflightRequest(StrictModel):
    source: str
    profile: str
    language: str | None = None
    bundle: str | None = None
    variant: str | None = None
    output: str | None = None
    format: str | None = None
    bitrate: str | int | None = None
    sample_rate: int | None = Field(default=None, gt=0)
    channels: int | None = Field(default=None, gt=0)
    rebuild_from: (
        Literal[
            "convert",
            "compile",
            "render_plan",
            "render",
            "compose",
            "export",
        ]
        | None
    ) = None
    replace_output: bool = False


class DocumentVoiceRequirementsRequest(StrictModel):
    path: str


class SourceChapterModel(StrictModel):
    number: int
    title: str
    source_id: str | None
    parent_id: str | None
    level: int | None
    char_count: int | None


class SourceCapabilitiesResponseModel(StrictModel):
    chapter_selection: bool
    persistent_workspace: bool
    default_output_format: str


class DocumentAdapterResponseModel(StrictModel):
    package: str
    available: bool
    version: str | None
    reason: str | None


class DocumentAdaptersResponseModel(StrictModel):
    pdf: DocumentAdapterResponseModel
    docx: DocumentAdapterResponseModel


class DocumentInspectionResponseModel(StrictModel):
    source: str
    kind: Literal["document"]
    metadata: dict[str, JsonValue]
    chapters: list[SourceChapterModel]
    capabilities: SourceCapabilitiesResponseModel
    adapters: DocumentAdaptersResponseModel


class DocumentVoiceRoleModel(StrictModel):
    name: str
    blocks: int


class DocumentVoiceRequirementsResponseModel(StrictModel):
    source: str
    roles: list[DocumentVoiceRoleModel]
    default_role_candidate: str | None
    uses_default_role: bool
    implicit_blocks: int


class VoiceProfileInspectRequest(StrictModel):
    path: str


class VoiceProfileCreateRequest(StrictModel):
    engine: str
    target: str
    language: str
    output: str
    role: str = "narrator"
    voice: str | None = None
    voicefolio_ref: str | None = None
    reference_wav: str | None = None
    prepared_voice: str | None = None
    voice_source: str | dict[str, JsonValue] | None = None
    speaker: str | int | None = None
    options: dict[str, JsonValue] = Field(default_factory=dict)
    pronunciation: PronunciationSelectionModel = Field(
        default_factory=lambda: PronunciationSelectionModel()
    )
    offline: bool = False
    refresh: bool = False
    replace: bool = False


class DocumentVoiceProfileCreateRequest(StrictModel):
    source: str
    output: str
    engine: str
    target: str
    language: str
    voices: dict[str, str] = Field(default_factory=dict)
    speakers: dict[str, str | int] = Field(default_factory=dict)
    aliases: dict[str, str] = Field(default_factory=dict)
    options: dict[str, dict[str, JsonValue]] = Field(default_factory=dict)
    pronunciation: dict[str, PronunciationSelectionModel] = Field(default_factory=dict)
    default_role: str | None = None
    offline: bool = False
    refresh: bool = False
    replace: bool = False


class VoiceProfileRoleResponseModel(StrictModel):
    role: str
    engine: str
    target: str
    language: str
    voice: str | None
    speaker: str | int | None
    options: dict[str, JsonValue]
    binding_details: dict[str, JsonValue]


class VoiceProfileResponseModel(StrictModel):
    path: str
    profile_id: str | None
    default_role: str
    roles: list[VoiceProfileRoleResponseModel]


class SpeechReplacementProfileInspectRequest(StrictModel):
    path: str


class SpeechReplacementProfileSaveRequest(StrictModel):
    path: str
    derive_possessives: bool = True
    replacements: dict[str, str]
    replace: bool = False


class SpeechReplacementProfileResponseModel(StrictModel):
    path: str
    profile_schema: str = Field(alias="schema")
    version: int
    derive_possessives: bool
    replacements: dict[str, str]
    effective_replacements: dict[str, str]
    fingerprint: str
    valid: bool


class SpeechInventoryRequestModel(StrictModel):
    source: str
    speech_profile: str | None = None
    chapters: str = "all"
    language: str | None = None
    spacy: Literal["off", "auto", "sm", "md", "lg", "trf"] = "off"
    include_existing: bool = True
    max_contexts: int = Field(default=2, ge=0, le=10)


class SpeechInventoryOccurrenceModel(StrictModel):
    section_id: str
    section_index: int
    paragraph_index: int | None
    context: str
    pos: str | None
    proper_noun: bool | None
    lemma: str | None


class SpeechInventoryCandidateModel(StrictModel):
    surface: str
    count: int
    reasons: list[str]
    section_ids: list[str]
    existing_spoken_forms: list[str]
    profile_replacement: str | None
    profile_shadowed: bool
    occurrences: list[SpeechInventoryOccurrenceModel]


class SpeechInventoryProfileResponseModel(StrictModel):
    path: str
    profile_schema: str = Field(alias="schema")
    version: int
    derive_possessives: bool
    replacements: dict[str, str]
    effective_replacements: dict[str, str]
    fingerprint: str


class SpeechInventoryResponseModel(StrictModel):
    source: str
    chapters: list[str]
    profile: SpeechInventoryProfileResponseModel | None
    candidates: list[SpeechInventoryCandidateModel]


class PronunciationSelectionModel(StrictModel):
    lexicons: list[str] | None = None
    g2lex_files: list[dict[str, JsonValue]] | None = None
    lexicon_data_policy: Literal["auto", "installed-only"] | None = None


class PronunciationAssetViewModel(StrictModel):
    asset_id: str | None = None
    filename: str | None = None
    sha256: str | None = None
    available: bool
    reason: str | None = None


class PronunciationSelectionViewModel(StrictModel):
    lexicons: list[str] | None = None
    g2lex_files: list[PronunciationAssetViewModel] | None = None
    lexicon_data_policy: Literal["auto", "installed-only"] | None = None


class PronunciationAssetResponseModel(StrictModel):
    asset_id: str
    filename: str
    size: int
    sha256: str
    engine: str
    created_at: str
    valid: bool
    compatible: bool | None = None
    reason: str | None = None
    logical_sha256: str | None = None
    language: str | None = None
    phoneme_encoding: str | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    diagnostics: list[str] = Field(default_factory=list)


class PronunciationCatalogResponseModel(StrictModel):
    engine: str
    language: str | None = None
    target: str | None = None
    entries: list[dict[str, JsonValue]]
    diagnostics: list[str] = Field(default_factory=list)
    catalog_available: bool | None = None
    provenance: JsonValue | None = None


class PronunciationStackSourceResponseModel(StrictModel):
    kind: str
    status: str
    selector: str | None = None
    asset_id: str | None = None
    sha256: str | None = None
    logical_sha256: str | None = None
    selected: bool = True
    effective: bool | None = None
    diagnostics: list[str] = Field(default_factory=list)


class PronunciationStackResponseModel(StrictModel):
    engine: str
    language: str
    target: str | None = None
    sources: list[PronunciationStackSourceResponseModel]
    precedence: list[str] = Field(default_factory=list)
    fallback: list[str] = Field(default_factory=list)
    unresolved: bool = False
    diagnostics: list[str] = Field(default_factory=list)


class SpeechSynthesizeRequestModel(StrictModel):
    text: str
    profile: str | None = None
    role: str | None = None
    engine: str | None = None
    target: str | None = None
    voice: str | None = None
    speaker: str | int | None = None
    language: str | None = None
    spacy_model_size: Literal["sm", "md", "lg", "trf"] | None = None
    engine_options: dict[str, JsonValue] = Field(default_factory=dict)
    pronunciation: PronunciationSelectionModel = Field(
        default_factory=PronunciationSelectionModel
    )
    offline: bool = False
    refresh: bool = False


class AudiobookMetadataModel(StrictModel):
    title: str | None = None
    subtitle: str | None = None
    author: str | None = None
    narrator: str | None = None
    series: str | None = None
    series_number: str | None = None
    language: str | None = None
    publisher: str | None = None
    year: str | None = None
    cover: str | None = None


class AudiobookRequestModel(StrictModel):
    source: str
    project: str | None = None
    chapters: str | None = None
    output: str | None = None
    language: str | None = None
    engine: str | None = None
    target: str | None = None
    voice: str | None = None
    engine_options: dict[str, JsonValue] = Field(default_factory=dict)
    pronunciation: PronunciationSelectionModel = Field(
        default_factory=PronunciationSelectionModel
    )
    speed: float | None = None
    spacy: Literal["off", "auto", "sm", "md", "lg", "trf"] | None = None
    speech_profile: str | None = None
    pause_timing: Literal["fixed", "natural", "engaging"] | None = None
    bitrate: str | int | None = None
    target_lufs: float | None = None
    metadata: AudiobookMetadataModel = Field(default_factory=AudiobookMetadataModel)
    title: str | None = None
    author: str | None = None
    cover: str | None = None
    offline: bool = False
    refresh: bool = False
    rebuild_from: str | None = None
    replace_output: bool = False
    fresh: bool = False
    new_variant: bool = False
    retention_policy: Literal["final", "rendered", "all"] = "all"


class AudiobookRequestViewModel(AudiobookRequestModel):
    pronunciation: PronunciationSelectionViewModel = Field(
        default_factory=PronunciationSelectionViewModel
    )


class JobSubmissionModel(StrictModel):
    request: AudiobookRequestModel
    explicit_fields: list[str] = Field(default_factory=list)


class DocumentJobSubmissionModel(StrictModel):
    request: DocumentPreflightRequest


class NarrationCreateRequestModel(StrictModel):
    project: str
    display_name: str
    baseline_id: str | None = None
    engine: str
    target: str
    voice: str | None = None
    engine_options: dict[str, JsonValue] = Field(default_factory=dict)
    pronunciation: PronunciationSelectionModel = Field(
        default_factory=PronunciationSelectionModel
    )
    speed: float | None = None
    output: str | None = None


class NarrationRenderActionModel(StrictModel):
    rebuild_from: (
        Literal[
            "convert",
            "compile",
            "render_plan",
            "render",
            "compose",
            "export",
        ]
        | None
    ) = None
    replace_output: bool = False
    retention_policy: Literal["final", "rendered", "all"] | None = None


class PreviewRequestModel(StrictModel):
    project: str
    narration_id: str | None = None
    text: str | None = None
    chapter: int | None = Field(default=None, ge=1)
    paragraph: int | None = Field(default=None, ge=1)


class ResourceOperationRequestModel(StrictModel):
    action: Literal["install", "update", "verify", "remove"]
    engine: str
    target: str
    quality: str | None = None
    source: str | None = None
    force: bool = False


class SpacyEnsureRequest(StrictModel):
    language: str
    tier: Literal["sm", "md", "lg", "trf"]
    offline: bool = False


class SpeechProfileInspectRequest(StrictModel):
    path: str


class ApiErrorModel(StrictModel):
    type: str
    message: str
    category: str | None
    code: str | None
    stage: str | None
    package: str | None
    selector: str | None
    details: dict[str, JsonValue] = Field(default_factory=dict)


class ApiErrorResponseModel(StrictModel):
    error: ApiErrorModel


class HealthResponseModel(StrictModel):
    ok: bool


class SystemResponseModel(StrictModel):
    api_version: int
    ttsforge_version: str | None
    python_version: str
    capabilities: dict[str, bool]


class AudiobookCapabilitiesResponseModel(StrictModel):
    source_inspection: bool
    synthesis_preview: bool
    m4b_export: bool
    persistent_workspace: bool
    available_engines: list[str]
    warnings: list[str]


class PythonRuntimeResponseModel(StrictModel):
    version: str
    executable: str


class SpecialistPackagesRuntimeResponseModel(StrictModel):
    ssmdconvert: str | None
    ssmd: str | None
    utterplan: str | None
    voicerender: str | None
    audiocompose: str | None


class PackageRuntimeResponseModel(StrictModel):
    ttsforge: str | None
    readio: str | None
    specialists: SpecialistPackagesRuntimeResponseModel


class RuntimeToolResponseModel(StrictModel):
    available: bool
    path: str | None


class AudioExportRuntimeResponseModel(StrictModel):
    available: bool
    version: str | None


class AudioRuntimeResponseModel(StrictModel):
    audioexport: AudioExportRuntimeResponseModel
    ffmpeg: RuntimeToolResponseModel
    ffprobe: RuntimeToolResponseModel


class RuntimeProblemResponseModel(StrictModel):
    code: Literal[
        "ffmpeg_missing",
        "ffprobe_missing",
        "audioexport_missing",
        "readio_missing",
    ]
    message: str


class RuntimeStatusResponseModel(StrictModel):
    python: PythonRuntimeResponseModel
    packages: PackageRuntimeResponseModel
    audio: AudioRuntimeResponseModel
    ready: bool
    problems: list[RuntimeProblemResponseModel]


class BookChapterResponseModel(StrictModel):
    number: int
    title: str
    source_id: str | None
    char_count: int | None


class BookInspectionResponseModel(StrictModel):
    source: str
    kind: str
    title: str | None
    author: str | None
    language: str | None
    chapters: list[BookChapterResponseModel]
    cover: str | None
    metadata: AudiobookMetadataModel = Field(default_factory=AudiobookMetadataModel)


class SourceImportStatusResponseModel(StrictModel):
    source_id: str
    path: str
    managed: bool
    temporary: bool
    retention_days: int
    claimed: bool
    created_at: str
    last_used_at: str | None


class SourceImportResponseModel(SourceImportStatusResponseModel):
    inspection: BookInspectionResponseModel


class DeleteSourceImportResponseModel(StrictModel):
    source_id: str
    deleted: bool


class EngineChoiceResponseModel(StrictModel):
    id: str
    version: str | None
    installed: bool
    runnable: bool
    features: list[str]
    reason: str | None


class TargetChoiceResponseModel(StrictModel):
    id: str
    languages: list[str]
    status: str
    runtime_available: bool
    default_voice: str | None
    voice_count: int
    qualities: list[str]
    voice_mode: str | None
    sample_rate: int | None
    features: list[str]
    reference_only: bool


class VoiceChoiceResponseModel(StrictModel):
    id: str
    language: str | None
    locale: str | None
    language_label: str | None
    gender: str
    default: bool
    runtime_available: bool


class EngineOptionResponseModel(StrictModel):
    name: str
    value_type: str | None
    required: bool
    default: JsonValue
    choices: list[JsonValue]
    minimum: int | float | None
    maximum: int | float | None
    description: str
    identity_affecting: bool
    runtime_only: bool


class SpacyModelResponseModel(StrictModel):
    language: str
    tier: str
    model: str
    installed: bool
    spacy_version: str | None
    model_version: str | None


class EngineModelResponseModel(StrictModel):
    engine: str
    target: str
    quality: str | None
    language: str | None
    label: str | None
    installed: bool
    available: bool
    state: Literal[
        "missing",
        "ready",
        "outdated",
        "partial",
        "corrupt",
        "unavailable",
        "unknown",
    ]
    local_version: str | None
    available_version: str | None
    update_state: Literal["current", "update_available", "unavailable", "unknown"]
    bytes_installed: int | None
    bytes_download: int | None
    storage_id: str | None
    installable: bool
    updatable: bool
    removable: bool
    verifiable: bool
    reason: str | None


class ResourceOperationErrorModel(StrictModel):
    code: str | None
    message: str
    category: str | None
    recoverable: bool
    suggested_action: str | None


class ResourceOperationResponseModel(StrictModel):
    id: str
    action: Literal["install", "update", "verify", "remove"]
    state: Literal["queued", "running", "completed", "failed"]
    engine: str
    target: str
    quality: str | None
    current: int | None
    total: int | None
    message: str | None
    result: EngineModelResponseModel | None
    error: ResourceOperationErrorModel | None


class SpeechProfileChoiceResponseModel(StrictModel):
    path: str
    name: str


class SpeechProfilesResponseModel(StrictModel):
    directory: str
    profiles: list[SpeechProfileChoiceResponseModel]


class SpeechProfileInspectResponseModel(StrictModel):
    path: str
    valid: bool


class SetupOriginsResponseModel(StrictModel):
    explicit: list[str]
    project: list[str]
    derived: list[str]


class SetupResolutionResponseModel(StrictModel):
    project: str
    configuration_variant: str | None
    reused_setup: bool
    inspection: BookInspectionResponseModel
    request: AudiobookRequestViewModel
    origins: SetupOriginsResponseModel


class WorkflowBlockerResponseModel(StrictModel):
    code: str
    message: str
    owner: str | None
    recoverable: bool
    suggested_action: str | None


class WorkflowStepResponseModel(StrictModel):
    stage: str
    package: str
    action: str
    selector: str | None
    reason: str
    state: str

    reason_code: str
    force: bool
    blockers: list[WorkflowBlockerResponseModel]


class WorkflowPlanResponseModel(StrictModel):
    source: str
    workspace: str | None
    workspace_mode: str
    output: str | None
    steps: list[WorkflowStepResponseModel]
    warnings: list[str]
    executable: bool
    variant: str | None


class DocumentWorkflowArtifactResponseModel(StrictModel):
    kind: str
    owner: str
    path: str | None
    identity: str | None
    state: str | None


class DocumentWorkflowStepResponseModel(StrictModel):
    stage: str
    package: str
    action: str
    selector: str | None
    reason: str
    reason_code: str
    force: bool
    state: str
    inputs: list[DocumentWorkflowArtifactResponseModel]
    outputs: list[DocumentWorkflowArtifactResponseModel]
    blockers: list[WorkflowBlockerResponseModel]
    details: dict[str, JsonValue]


class DocumentWorkflowPlanResponseModel(StrictModel):
    schema_version: int
    executable: bool
    source: str
    workspace: str | None
    workspace_mode: Literal["temporary", "persistent"]
    variant: str | None
    output: str | None
    steps: list[DocumentWorkflowStepResponseModel]
    warnings: list[str]


class PreflightResponseModel(StrictModel):
    project: str
    configuration_variant: str | None
    reused_setup: bool
    spacy_model: SpacyModelResponseModel | None
    request: AudiobookRequestViewModel
    workflow: WorkflowPlanResponseModel


class ProjectSetupResponseModel(StrictModel):
    project: str
    variant: str | None
    saved_setup: AudiobookRequestViewModel | None


class ProjectVariantResponseModel(StrictModel):
    variant_key: str
    output: str | None
    engine: str | None
    target: str | None
    voice: str | None
    error: str | None


class NarrationResponseModel(StrictModel):
    id: str
    display_name: str
    primary: bool
    output: str | None
    engine: str | None
    target: str | None
    voice: str | None
    error: str | None
    state: Literal[
        "not_started", "partial", "running", "complete", "failed", "stale", "unknown"
    ] = "unknown"
    export_available: bool | None = None
    intermediate_audio: Literal["retained", "pruned", "partial", "unknown"] = "unknown"


class NarrationListResponseModel(StrictModel):
    project: str
    narrations: list[NarrationResponseModel]


class NarrationDeleteResponseModel(StrictModel):
    deleted: bool


class ProjectInfoResponseModel(StrictModel):
    project: str
    saved_setup: AudiobookRequestViewModel | None
    workflow: WorkflowPlanResponseModel | None
    variants: list[ProjectVariantResponseModel]
    narrations: list[NarrationResponseModel]


class ProjectSummaryResponseModel(StrictModel):
    project_id: str
    title: str | None
    author: str | None
    source: str | None
    project: str
    chapter_count: int
    selected_chapter_count: int
    narrations: list[NarrationResponseModel]
    primary_narration_id: str | None
    outputs: list[str]
    qc_state: str | None
    active_job_id: str | None
    last_activity: str | None
    error: str | None


class LibraryProjectsResponseModel(StrictModel):
    root: str
    projects: list[ProjectSummaryResponseModel]


class ProjectPathRequestModel(StrictModel):
    project: str


class ProjectMetadataSetRequestModel(StrictModel):
    project: str
    metadata: AudiobookMetadataModel


class ProjectQcRequestModel(StrictModel):
    project: str
    narration_id: str | None = None


class ChapterSelectionRequestModel(StrictModel):
    project: str
    selection: str


class QcFindingResponseModel(StrictModel):
    id: str
    severity: Literal["pass", "warning", "error", "unknown"]
    section: str
    message: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


class QcReportResponseModel(StrictModel):
    project: str
    narration_id: str | None
    passed: bool
    findings: list[QcFindingResponseModel]


class AudiobookMetadataViewResponseModel(StrictModel):
    project: str
    source: str
    source_metadata: AudiobookMetadataModel
    overrides: AudiobookMetadataModel
    effective: AudiobookMetadataModel


class MetadataValidationResponseModel(StrictModel):
    project: str
    valid: bool
    findings: list[QcFindingResponseModel]


class ChapterStatusResponseModel(StrictModel):
    number: int
    title: str
    source_id: str | None
    char_count: int | None
    selected: bool
    workflow_state: str | None
    estimated_duration_seconds: float | None
    final_duration_seconds: float | None


class ChapterListResponseModel(StrictModel):
    project: str
    chapters: list[ChapterStatusResponseModel]


class ChapterSelectionResponseModel(StrictModel):
    project: str
    selection: str
    selected_chapters: list[int]


class ApplicationEventResponseModel(StrictModel):
    stage: str
    kind: str
    message: str | None
    package: str | None
    selector: str | None
    current: int | None
    total: int | None
    elapsed_seconds: float | None
    details: dict[str, JsonValue]


class StageExecutionResponseModel(StrictModel):
    stage: str
    package: str
    action: str
    state_before: str
    state_after: str | None
    elapsed_seconds: float
    reason_code: str


class ExecutionSummaryResponseModel(StrictModel):
    stages: list[StageExecutionResponseModel]
    specialist_versions: dict[str, str | None]
    elapsed_seconds: float


class ConversionResultResponseModel(StrictModel):
    output: str
    workspace: str | None
    workspace_mode: str
    executed_stages: list[str]
    reused_stages: list[str]
    warnings: list[str]
    variant: str | None
    execution: ExecutionSummaryResponseModel | None
    retention: dict[str, JsonValue] | None = None


class DocumentRenderResultResponseModel(StrictModel):
    output: str
    workspace: str | None
    workspace_mode: Literal["temporary", "persistent"]
    executed_stages: list[str]
    reused_stages: list[str]
    warnings: list[str]
    variant: str
    report: dict[str, JsonValue] | None = None
    retention: dict[str, JsonValue] | None = None


JobKindLiteral = Literal["audiobook", "document"]

JobStateLiteral = Literal[
    "queued", "preparing", "running", "completed", "failed", "cancelled"
]


class JobStateEventResponseModel(StrictModel):
    type: Literal["job.state"]
    state: JobStateLiteral


class JobPreparedEventResponseModel(StrictModel):
    type: Literal["job.prepared"]
    project: str | None
    output: str | None
    kind: JobKindLiteral = "audiobook"
    workspace: str | None = None


class JobWorkflowEventResponseModel(StrictModel):
    type: Literal["workflow.event"]
    event: ApplicationEventResponseModel


class JobResultEventResponseModel(StrictModel):
    type: Literal["job.result"]
    result: ConversionResultResponseModel | DocumentRenderResultResponseModel
    kind: JobKindLiteral = "audiobook"


class JobErrorEventResponseModel(StrictModel):
    type: Literal["job.error"]
    error: ApiErrorModel
    kind: JobKindLiteral = "audiobook"


JobEventPayload = Annotated[
    JobStateEventResponseModel
    | JobPreparedEventResponseModel
    | JobWorkflowEventResponseModel
    | JobResultEventResponseModel
    | JobErrorEventResponseModel,
    Field(discriminator="type"),
]


class JobCreateResponseModel(StrictModel):
    id: str
    state: JobStateLiteral


class JobSummaryResponseModel(StrictModel):
    id: str
    state: JobStateLiteral
    created_at: str
    started_at: str | None
    finished_at: str | None
    project: str | None
    workspace: str | None = None
    output: str | None
    narration_id: str | None
    retry_of: str | None
    event_sequence: int
    kind: JobKindLiteral = "audiobook"


class JobListResponseModel(StrictModel):
    jobs: list[JobSummaryResponseModel]


class JobStatusResponseModel(JobSummaryResponseModel):
    progress: ApplicationEventResponseModel | None
    result: ConversionResultResponseModel | DocumentRenderResultResponseModel | None
    error: ApiErrorModel | None


class JobEventResponseModel(StrictModel):
    seq: int
    timestamp: str
    event: JobEventPayload


class JobEventsPageResponseModel(StrictModel):
    first: int
    next: int
    truncated: bool
    events: list[JobEventResponseModel]
