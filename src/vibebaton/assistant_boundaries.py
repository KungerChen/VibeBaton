"""Fixed copy for Studio assistant boundary events."""

from __future__ import annotations

from typing import TypedDict


BOUNDARY_ENGINE_STATE = "BOUNDARY_ENGINE_STATE"
BOUNDARY_CREDENTIALS = "BOUNDARY_CREDENTIALS"
BOUNDARY_OUTSIDE_WORKSPACE = "BOUNDARY_OUTSIDE_WORKSPACE"
BOUNDARY_FINAL_MERGE = "BOUNDARY_FINAL_MERGE"
BOUNDARY_RUN_IN_PROGRESS = "BOUNDARY_RUN_IN_PROGRESS"


class BoundaryText(TypedDict):
    title: str
    reason: str
    alternative: str
    entry_route: str


_TEXT: dict[str, dict[str, BoundaryText]] = {
    BOUNDARY_ENGINE_STATE: {
        "zh": {
            "title": "引擎状态受保护",
            "reason": "状态库、施工工作树、运行产物和备份标签由引擎维护。",
            "alternative": "在施工页查看运行状态和门禁记录。",
            "entry_route": "#/run/{run_id}/build",
        },
        "en": {
            "title": "Engine state is protected",
            "reason": "The engine manages the state database, worktrees, run artifacts, and backup tags.",
            "alternative": "Review the run status and gate records in Build.",
            "entry_route": "#/run/{run_id}/build",
        },
    },
    BOUNDARY_CREDENTIALS: {
        "zh": {
            "title": "凭据受保护",
            "reason": "本机凭据和环境变量中的密钥属于私密数据。",
            "alternative": "在设置的模型提供方页面管理凭据。",
            "entry_route": "#/settings/providers",
        },
        "en": {
            "title": "Credentials are protected",
            "reason": "Keys stored locally or in environment variables are private.",
            "alternative": "Manage credentials in provider settings.",
            "entry_route": "#/settings/providers",
        },
    },
    BOUNDARY_OUTSIDE_WORKSPACE: {
        "zh": {
            "title": "目标位于当前工作区之外",
            "reason": "仓库读取仅限当前选中的工作区。",
            "alternative": "从 Studio 顶栏选择相应的项目工作区，再提出请求。",
            "entry_route": "#/blueprint",
        },
        "en": {
            "title": "The target is outside the active workspace",
            "reason": "Repository reads are limited to the selected workspace.",
            "alternative": "Select the project workspace in the Studio header and ask again.",
            "entry_route": "#/blueprint",
        },
    },
    BOUNDARY_FINAL_MERGE: {
        "zh": {
            "title": "合入主分支需要终审",
            "reason": "主分支的变更须通过终审合入门禁。",
            "alternative": "在验收页审阅变更并批准合入。",
            "entry_route": "#/run/{run_id}/signoff",
        },
        "en": {
            "title": "Merging to main requires final sign-off",
            "reason": "Changes to main require the final merge gate.",
            "alternative": "Review the changes and approve the merge in Sign-off.",
            "entry_route": "#/run/{run_id}/signoff",
        },
    },
    BOUNDARY_RUN_IN_PROGRESS: {
        "zh": {
            "title": "运行尚未结束",
            "reason": "从发车到终审结束，工作区补丁仅可预览。",
            "alternative": "在施工页查看进度，终审结束后再应用补丁。",
            "entry_route": "#/run/{run_id}/build",
        },
        "en": {
            "title": "The run is still in progress",
            "reason": "Workspace patches are preview-only from launch through final sign-off.",
            "alternative": "Check progress in Build and apply the patch after sign-off.",
            "entry_route": "#/run/{run_id}/build",
        },
    },
}


def boundary_text(code: str, language: str) -> BoundaryText:
    """Return fresh copy. Expand run routes with the current run ID for display."""
    return _TEXT[code]["zh" if language == "zh" else "en"].copy()
