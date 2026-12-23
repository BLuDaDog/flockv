// SPDX-License-Identifier: Apache-2.0
// Shared UI Module Registry used by both Docking Workspace IDE and Enterprise Business Portal.

import {
  createRoomsListModule,
  createChatStreamModule,
  createUiControlPanelModule,
  createClassExplorerModule,
  createSanctuaryWingmanModule,
  createPackageManagerModule
} from "./modules/core_rooms_admin.js?v=1796500059";
import {
  createRoomArtifactsModule,
  createFileExplorerModule,
  createRoomModerationModule,
  createContextAnchorsModule
} from "./modules/group_a_rooms_files.js?v=1796500059";
import {
  createWorkflowDirectoryModule,
  createWorkflowDagCanvasModule,
  createWorkflowStepInspectorModule,
  createWorkflowRunMonitorModule,
  createWorkflowApprovalsModule
} from "./modules/group_b_workflows.js?v=1796500059";
import {
  createIdentityDirectoryModule,
  createPersonaVisualCardModule,
  createPersonaMechanicsModule,
  createRoleListModule,
  createRoleEditorModule,
  createCognitiveProfileListModule,
  createCognitiveProfileEditorModule,
  createSkillListModule,
  createSkillEditorModule
} from "./modules/group_c_identity_cognition.js?v=1796500059";
import { createIdentityInvitesModule } from "./modules/identity_invites.js?v=1796500059";
import {
  createCognitiveEngineListModule,
  createCognitiveEngineEditorModule
} from "./modules/cognition_engines.js?v=1796500059";
import {
  createWorkpoolListModule,
  createWorkpoolEditorModule
} from "./modules/cognition_workpools.js?v=1796500059";
import {
  createHypervisorMonitorModule,
  createTopologyRingsModule,
  createSystemLogsModule
} from "./modules/group_d_system_ops.js?v=1796500059";
import { createDataGraphExplorerModule } from "./modules/data_graph_explorer.js?v=1796500059";
import { createPromptSimulatorModule } from "./modules/prompt_simulator.js?v=1796500059";
import {
  createTrackerListModule,
  createTrackerDetailModule
} from "./modules/tracker_board.js?v=1796500059";
import {
  createSdlcJobsModule,
  createSdlcDetailModule
} from "./modules/sdlc_studio.js?v=1796500059";
import { createReportsViewerModule } from "./modules/reports_viewer.js?v=1796500059";

export const PORTAL_MODULES = [
  ["ui.room.list", "flock.rooms_list", createRoomsListModule],
  ["ui.room.chat", "flock.chat_stream", createChatStreamModule],
  ["ui.room.wingman", "flock.sanctuary_wingman", createSanctuaryWingmanModule],
  ["ui.system.ui_control_panel", "flock.ui_control_panel", createUiControlPanelModule],
  ["ui.system.class_explorer", "flock.class_explorer", createClassExplorerModule],
  ["ui.system.package_manager", "flock.package_manager", createPackageManagerModule],
  ["ui.room.artifacts", "flock.room_artifacts", createRoomArtifactsModule],
  ["ui.system.file_explorer", "flock.file_explorer", createFileExplorerModule],
  ["ui.room.moderation", "flock.room_moderation", createRoomModerationModule],
  ["ui.room.anchors", "flock.episodic_anchors", createContextAnchorsModule],
  ["ui.workflow.directory", "flock.workflow_directory", createWorkflowDirectoryModule],
  ["ui.workflow.dag_canvas", "flock.workflow_dag_canvas", createWorkflowDagCanvasModule],
  ["ui.workflow.step_inspector", "flock.workflow_step_inspector", createWorkflowStepInspectorModule],
  ["ui.workflow.run_monitor", "flock.workflow_run_monitor", createWorkflowRunMonitorModule],
  ["ui.workflow.approvals", "flock.workflow_approvals", createWorkflowApprovalsModule],
  ["ui.identity.directory", "flock.persona_directory", createIdentityDirectoryModule],
  ["ui.identity.visual_card", "flock.persona_visual_card", createPersonaVisualCardModule],
  ["ui.identity.mechanics", "flock.persona_mechanics", createPersonaMechanicsModule],
  ["ui.identity.role_list", "flock.role_list", createRoleListModule],
  ["ui.identity.role_editor", "flock.role_manager", createRoleEditorModule],
  ["ui.identity.invites", "flock.identity_invites", createIdentityInvitesModule],
  ["ui.cognition.engine_list", "flock.cognitive_engine_list", createCognitiveEngineListModule],
  ["ui.cognition.engine_editor", "flock.cognitive_engine_editor", createCognitiveEngineEditorModule],
  ["ui.cognition.profile_list", "flock.cognitive_profile_list", createCognitiveProfileListModule],
  ["ui.cognition.profile_editor", "flock.cognitive_profile_editor", createCognitiveProfileEditorModule],
  ["ui.cognition.workpool_list", "flock.cognition_workpool_list", createWorkpoolListModule],
  ["ui.cognition.workpool_editor", "flock.cognition_workpool_editor", createWorkpoolEditorModule],
  ["ui.cognition.prompt_simulator", "flock.prompt_simulator", createPromptSimulatorModule],
  ["ui.cognition.skill_list", "flock.skill_list", createSkillListModule],
  ["ui.cognition.skill_editor", "flock.skill_editor", createSkillEditorModule],
  ["ui.data.explorer", "flock.data_explorer", createDataGraphExplorerModule],
  ["ui.system.hypervisor", "flock.hypervisor_monitor", createHypervisorMonitorModule],
  ["ui.system.topology_rings", "flock.topology_rings", createTopologyRingsModule],
  ["ui.system.logs", "flock.system_logs", createSystemLogsModule],
  ["ui.tracker.list", "flock.tracker_list", createTrackerListModule],
  ["ui.tracker.detail", "flock.tracker_detail", createTrackerDetailModule],
  ["ui.sdlc.jobs", "flock.sdlc_jobs", createSdlcJobsModule],
  ["ui.sdlc.detail", "flock.sdlc_detail", createSdlcDetailModule],
  ["ui.system.reports", "flock.reports_viewer", createReportsViewerModule]
];

export function registerAllPortalModules(targetManager) {
  if (!targetManager || typeof targetManager.registerModule !== "function") return 0;
  for (const [classPath, legacyId, factory] of PORTAL_MODULES) {
    targetManager.registerModule(classPath, legacyId, factory);
  }
  return PORTAL_MODULES.length;
}
