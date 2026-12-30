#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
作者: [weego/WXAI-Team]
最后更新: 2026-02-20
"""

from .version import __version__
from .core import LightAgent, LightSwarm
from .protocol import (
    MemoryAdmissionDecision,
    MemoryCandidate,
    MemoryPolicy,
    MemoryProtocol,
    MemoryPromotionDecision,
    MemoryScope,
)
from .tools import ToolRegistry, ToolLoader, AsyncToolDispatcher
from .errors import (
    LightAgentError,
    LightAgentErrorInfo,
    ERROR_TAXONOMY,
    classify_exception,
    format_error_code,
    format_lightagent_error,
)
from .result import RunResult, StreamEvent
from .tracing import (
    JsonlTraceExporter,
    TraceEvent,
    TraceExporter,
    TraceRecorder,
    TraceSummary,
    export_trace,
    normalize_usage,
    summarize_trace,
)
from .evaluation import EvaluationCase, EvaluationCaseResult, EvaluationReport, LightEvaluator
from .hooks import HookContext, HookDecision, HookManager, PolicyHook
from .review import (
    ApprovalDecision,
    ApprovalRequest,
    HumanApprovalHook,
    HumanFeedback,
    InMemoryReviewStore,
    JsonReviewStore,
)
from .guardrails import (
    DEFAULT_PRIVACY_PATTERNS,
    GuardrailDecision,
    GuardrailManager,
    high_risk_parameter_guardrail,
    output_redaction_guardrail,
    privacy_input_guardrail,
    sensitive_tool_confirmation_guardrail,
)
from .cancellation import CancellationToken
from .flow import JsonLightFlowStore, LightFlow, LightFlowResult, LightFlowStep, LightFlowStepResult
from .shared_memory import SharedMemoryPool, SharedMemoryRecord
from .logger import LoggerManager
from .skills import SkillManager, Skill
from .skill_tools import create_skill_tools
from .connectors import (
    ConnectorDiagnostic,
    ConnectorManifest,
    ConnectorValidationReport,
    ConnectorValidator,
    validate_connector,
)
from .session import (
    SESSION_SCHEMA_VERSION,
    CompactionResult,
    ContextBudget,
    ContextCompactor,
    ContextProjector,
    InMemorySessionStore,
    JsonlSessionStore,
    Session,
    SessionCheckpoint,
    SessionEvent,
    SessionMigrationRegistry,
    SessionReplay,
    SessionStore,
    SqliteSessionStore,
    session_migrations,
)
from .capabilities import (
    BaseCapabilityProvider,
    BrowserProvider,
    CapabilityProvider,
    CapabilityRegistry,
    CapabilityRisk,
    CapabilityScope,
    CapabilitySpec,
    CredentialProvider,
    FileSystemProvider,
    InteractionProvider,
    LSPProvider,
    MemoryProvider,
    MemoryProviderAdapter,
    ModelProvider,
    PermissionSet,
    PolicyDecision,
    PolicyEngine,
    PolicyRequest,
    ProviderHealth,
    RAGProvider,
    RuntimeContext,
    SandboxProvider,
    ShellProvider,
    SubagentProvider,
    TelemetryProvider,
    TerminalProvider,
    ToolProvider,
    ToolProviderAdapter,
    WebProvider,
    WorkflowProvider,
)
from .security import (
    APPROVAL_TOKEN_SCHEMA_VERSION,
    PROVIDER_MANIFEST_SCHEMA_VERSION,
    SECURITY_CONTEXT_SCHEMA_VERSION,
    ApprovalToken,
    CapabilityGate,
    ProviderManifest,
    SecurityContext,
    canonical_digest,
)
from .dag import (
    DAG_SCHEMA_VERSION,
    CallableVerifier,
    DAGConfig,
    DAGError,
    DAGRunResult,
    DAGRunStatus,
    DAGTaskStatus,
    DecompositionProposal,
    LightDAG,
    LightDAGProvider,
    LocalArtifactStore,
    SqliteTaskGraphStore,
    TaskOutcome,
    TaskSpec,
    VerificationVerdict,
)
from .runtime import (
    AgentInbox,
    AgentRuntime,
    BudgetExceeded,
    BudgetLimits,
    BudgetManager,
    BudgetUsage,
    Goal,
    GoalManager,
    GoalStatus,
    InboxMessage,
    InboxMessageStatus,
    InboxMessageType,
    JobManager,
    JobRecord,
    JobStatus,
    ProgressState,
    ProgressTracker,
    SubagentManager,
    SubagentRecord,
)
from .knowledge import (
    MCPProviderAdapter,
    RetrievalDocument,
    RetrievalProvider,
    RetrievalResult,
    SessionSearchProvider,
    SkillProviderAdapter,
    SqliteFTSRetrievalProvider,
    WorkflowProviderAdapter,
)
from .builtin_tools.safe_expression import (
    SafeExpressionError,
    evaluate_safe_expression,
    safe_expression,
)
from .builtin_tools.python_executor import (
    execute_python_code,
    execute_python_file,
    execute_python_code_stream
)
from .builtin_tools.nos import upload_file_to_oss
from .backends import AgentBackend, BackendCapabilities, BackendError, BackendEvent, BackendProbe, BackendRequest, BackendResult, BackendSessionStore, CodexBackend
from .workspace import LocalWorkspaceProvider, WorkspaceExecutionProvider, WorkspaceSession
from .backends.native import NativeBackend
from .backends.worker import BackendWorkerAdapter

__all__ = [
    "AgentBackend", "BackendCapabilities", "BackendError", "BackendEvent",
    "BackendRequest", "BackendResult", "CodexBackend", "NativeBackend",
    "BackendProbe", "BackendSessionStore",
    "BackendWorkerAdapter", "LocalWorkspaceProvider", "WorkspaceExecutionProvider", "WorkspaceSession",
    "__version__",
    "LightAgent",
    "LightSwarm",
    "MemoryProtocol",
    "MemoryAdmissionDecision",
    "MemoryCandidate",
    "MemoryPromotionDecision",
    "MemoryPolicy",
    "MemoryScope",
    "ToolRegistry",
    "ToolLoader",
    "AsyncToolDispatcher",
    "LightAgentError",
    "LightAgentErrorInfo",
    "ERROR_TAXONOMY",
    "classify_exception",
    "format_error_code",
    "format_lightagent_error",
    "RunResult",
    "StreamEvent",
    "TraceEvent",
    "TraceExporter",
    "TraceRecorder",
    "TraceSummary",
    "JsonlTraceExporter",
    "summarize_trace",
    "normalize_usage",
    "export_trace",
    "EvaluationCase",
    "EvaluationCaseResult",
    "EvaluationReport",
    "LightEvaluator",
    "HookContext",
    "HookDecision",
    "HookManager",
    "PolicyHook",
    "ApprovalRequest",
    "ApprovalDecision",
    "HumanApprovalHook",
    "HumanFeedback",
    "InMemoryReviewStore",
    "JsonReviewStore",
    "DEFAULT_PRIVACY_PATTERNS",
    "GuardrailDecision",
    "GuardrailManager",
    "high_risk_parameter_guardrail",
    "output_redaction_guardrail",
    "privacy_input_guardrail",
    "sensitive_tool_confirmation_guardrail",
    "LightFlow",
    "JsonLightFlowStore",
    "LightFlowResult",
    "LightFlowStep",
    "LightFlowStepResult",
    "CancellationToken",
    "SharedMemoryPool",
    "SharedMemoryRecord",
    "LoggerManager",
    "MCPClientManager",
    "SkillManager",
    "Skill",
    "create_skill_tools",
    "ConnectorDiagnostic",
    "ConnectorManifest",
    "ConnectorValidationReport",
    "ConnectorValidator",
    "validate_connector",
    "SESSION_SCHEMA_VERSION",
    "SessionEvent",
    "SessionCheckpoint",
    "SessionReplay",
    "Session",
    "SessionStore",
    "SessionMigrationRegistry",
    "session_migrations",
    "InMemorySessionStore",
    "JsonlSessionStore",
    "SqliteSessionStore",
    "ContextProjector",
    "ContextBudget",
    "ContextCompactor",
    "CompactionResult",
    "CapabilityScope",
    "CapabilityRisk",
    "CapabilitySpec",
    "ProviderHealth",
    "RuntimeContext",
    "CapabilityProvider",
    "BaseCapabilityProvider",
    "ModelProvider",
    "ToolProvider",
    "FileSystemProvider",
    "ShellProvider",
    "TerminalProvider",
    "BrowserProvider",
    "WebProvider",
    "LSPProvider",
    "MemoryProvider",
    "RAGProvider",
    "SubagentProvider",
    "WorkflowProvider",
    "InteractionProvider",
    "SandboxProvider",
    "CredentialProvider",
    "TelemetryProvider",
    "PermissionSet",
    "PolicyRequest",
    "PolicyDecision",
    "PolicyEngine",
    "CapabilityRegistry",
    "ToolProviderAdapter",
    "MemoryProviderAdapter",
    "SECURITY_CONTEXT_SCHEMA_VERSION",
    "APPROVAL_TOKEN_SCHEMA_VERSION",
    "PROVIDER_MANIFEST_SCHEMA_VERSION",
    "SecurityContext",
    "ApprovalToken",
    "ProviderManifest",
    "CapabilityGate",
    "canonical_digest",
    "DAG_SCHEMA_VERSION",
    "DAGConfig",
    "DAGError",
    "DAGRunStatus",
    "DAGTaskStatus",
    "DAGRunResult",
    "TaskSpec",
    "TaskOutcome",
    "DecompositionProposal",
    "VerificationVerdict",
    "SqliteTaskGraphStore",
    "LocalArtifactStore",
    "CallableVerifier",
    "LightDAGProvider",
    "LightDAG",
    "InboxMessageType",
    "InboxMessageStatus",
    "InboxMessage",
    "AgentInbox",
    "GoalStatus",
    "Goal",
    "GoalManager",
    "BudgetLimits",
    "BudgetUsage",
    "BudgetExceeded",
    "BudgetManager",
    "ProgressState",
    "ProgressTracker",
    "JobStatus",
    "JobRecord",
    "JobManager",
    "SubagentRecord",
    "SubagentManager",
    "AgentRuntime",
    "RetrievalDocument",
    "RetrievalResult",
    "RetrievalProvider",
    "SqliteFTSRetrievalProvider",
    "SessionSearchProvider",
    "SkillProviderAdapter",
    "MCPProviderAdapter",
    "WorkflowProviderAdapter",
    "execute_python_code",
    "execute_python_file",
    "execute_python_code_stream",
    "upload_file_to_oss",
    "SafeExpressionError",
    "evaluate_safe_expression",
    "safe_expression",
]

from .persistent import AgentService, AgentHandle, ChatHandle, ServiceStartupError, BackendFailure, RetryPolicy
__all__ += ["AgentService", "AgentHandle", "ChatHandle", "ServiceStartupError", "BackendFailure", "RetryPolicy"]


def __getattr__(name):
    if name in ("ClaudeMemClient", "ClaudeMemMemory"):
        from . import claude_mem
        return getattr(claude_mem, name)
    if name == "MCPClientManager":
        from .mcp_client_manager import MCPClientManager
        return MCPClientManager
    if name in ("ResearchContract", "ResearchEvaluator", "PromotionPolicy", "AgentVersion"):
        from .extensions import legacy_export
        return legacy_export(name)
    raise AttributeError(name)

from .backends import CodexAppServerBackend, MCPToolBridge
__all__ += ["CodexAppServerBackend", "MCPToolBridge"]
from .persistent import (ExecutionService, ExecutionHandle, ExecutionLimits, ExecutionRequirements,
                         BudgetLedger, LedgerLimitExceeded, ControlStore, EXECUTION_SCHEMA_VERSION)
from .session import SequenceConflict
__all__ += ["ExecutionService", "ExecutionHandle", "ExecutionLimits", "ExecutionRequirements",
            "BudgetLedger", "LedgerLimitExceeded", "ControlStore", "EXECUTION_SCHEMA_VERSION", "SequenceConflict"]
from .persistent.interactions import InteractionRequests, INTERACTION_SCHEMA_VERSION
from .persistent.wakeups import WakeupScheduler, WAKEUP_SCHEMA_VERSION
__all__ += ["InteractionRequests", "INTERACTION_SCHEMA_VERSION", "WakeupScheduler", "WAKEUP_SCHEMA_VERSION"]
from .history import HistoryBundle
from .job_lifecycle import JobConflict
__all__ += ["HistoryBundle", "JobConflict"]
from .supply_chain import (ProviderAttestation, ProviderTrustStore, AttestedProvider,
                           TrustError, artifact_digest, SUPPLY_CHAIN_SCHEMA_VERSION)
__all__ += ["ProviderAttestation", "ProviderTrustStore", "AttestedProvider", "TrustError",
            "artifact_digest", "SUPPLY_CHAIN_SCHEMA_VERSION"]
