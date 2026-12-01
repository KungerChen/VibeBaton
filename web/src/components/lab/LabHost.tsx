import './LabHost.css';
import '../RecipeTransferModals.css';
import type { CSSProperties, ReactNode } from 'react';
import { buildShareUrl } from '../../engine/shareUrl';
import { useI18n } from '../../i18n';
import { CanvasWorkspace } from '../CanvasWorkspace';
import { LeftSidebar } from '../LeftSidebar';
import { PlaybackBar } from '../PlaybackBar';
import { QuickStartModal } from '../QuickStartModal';
import { RightInspector } from '../RightInspector';
import { SplitHandle } from '../SplitHandle';
import {
  DEFAULT_INSPECTOR_WIDTH, DEFAULT_SIDEBAR_WIDTH, MAX_INSPECTOR_WIDTH, MAX_SIDEBAR_WIDTH,
  MIN_INSPECTOR_WIDTH, MIN_SIDEBAR_WIDTH,
} from '../splitPane';
import { GuidedTourOverlay } from '../tour/GuidedTourOverlay';
import { ExportRecipeModal } from '../transfer/ExportRecipeModal';
import { ImportTransferModal } from '../transfer/ImportTransferModal';
import { Button } from '../ui/button';
import { lineupFromGraph, type LabLineupHandoff } from './labLineup';
import { useLabState, type LabStateOptions } from './useLabState';

interface LabHostProps extends Omit<LabStateOptions, 'locale'> {
  onLaunchWithLineup?: (handoff: LabLineupHandoff) => void;
  renderHeader(options: { graphName: string; replayActive: boolean; onOpenGuide(): void }): ReactNode;
}

export function LabHost({ client, active, apiMode, sharedRecipeHash, onToast, onLaunchWithLineup, renderHeader }: LabHostProps) {
  const { locale, messages } = useI18n();
  const lab = useLabState({ client, active, apiMode, locale, sharedRecipeHash, onToast });
  const panes = [
    { id: 'canvas', label: messages.tabs.canvas },
    { id: 'sidebar', label: messages.tabs.sidebar },
    { id: 'inspector', label: messages.tabs.inspector },
  ] as const;
  return (
    <div className="app lab-host" hidden={!active} style={{
      '--sidebar-w': `${lab.paneWidths.sidebar}px`,
      '--inspector-w': `${lab.paneWidths.inspector}px`,
    } as CSSProperties}>
      {active ? renderHeader({ graphName: lab.graph.name, replayActive: lab.replayActive, onOpenGuide: () => lab.setGuideOpen(true) }) : null}
      <div className="lab-banner" role="note" data-lab-banner>
        <span className="lab-banner__text">{messages.lab.banner}</span>
        {onLaunchWithLineup ? (
          <Button variant="default" size="sm" className="lab-banner__launch" onClick={() => onLaunchWithLineup(lineupFromGraph(lab.graph))}>
            {messages.lab.launchWithLineup}
          </Button>
        ) : null}
      </div>
      <nav className="app-tabs tabs" aria-label={messages.tabs.ariaLabel}>
        {panes.map(({ id, label }) => (
          <button
            className={`tab${lab.pane === id ? ' tab--active' : ''}`}
            key={id}
            type="button"
            aria-pressed={lab.pane === id}
            aria-controls={`workspace-${id}`}
            onClick={() => lab.setPane(id)}
          >
            {label}
          </button>
        ))}
      </nav>
      <div className="app-pane app-pane--sidebar" id="workspace-sidebar" data-active={lab.pane === 'sidebar'}>
        <LeftSidebar
          presets={lab.presets}
          currentGraphId={lab.graph.id}
          onSelectPreset={lab.onSelectPreset}
          onAddNode={lab.onAddNode}
          onOpenTransfer={(kind) => { if (kind !== 'export-case') lab.setTransferModal(kind); }}
          caseExportAvailable={false}
          validation={lab.validation}
        />
      </div>
      <SplitHandle
        ariaLabel={messages.splitPane.sidebarHandleLabel}
        hint={messages.splitPane.resizeHint}
        value={lab.paneWidths.sidebar}
        min={MIN_SIDEBAR_WIDTH}
        max={MAX_SIDEBAR_WIDTH}
        defaultValue={DEFAULT_SIDEBAR_WIDTH}
        side="left"
        onChange={(sidebar) => lab.setPaneWidths((current) => ({ ...current, sidebar }))}
      />
      <main className="app-pane app-pane--canvas" id="workspace-canvas" data-active={lab.pane === 'canvas'}>
        <CanvasWorkspace
          key={lab.canvasKey}
          readOnly={!active}
          nodes={lab.nodes}
          edges={lab.edges}
          onNodesChange={lab.onNodesChange}
          onEdgesChange={lab.onEdgesChange}
          onConnect={lab.onConnect}
          onSelectionChange={lab.setSelection}
          activeEdgeIds={lab.activeEdgeIds}
          traversedEdgeIds={lab.traversedEdgeIds}
        >
          <PlaybackBar
            scenario={lab.scenario}
            presetName={lab.graph.name}
            scenarioSupport={lab.scenarioSupport}
            onSwitchPresetScenario={lab.onSwitchPresetScenario}
            onScenarioChange={lab.onScenarioSelect}
            replayActive={lab.replayActive}
            onToggleReplay={lab.onToggleReplay}
            onExitReplay={() => lab.leaveReplay()}
            activeCaseId={lab.activeCaseId}
            activeCaseTitle={lab.activeCase.title}
            isCustomCaseActive={lab.isCustomCaseActive}
            replayCaseLabel={lab.replayCaseLabel}
            savedCases={lab.savedCases.map(({ case_id, title }) => ({ case_id, title }))}
            summaryPill={lab.replayActive ? lab.summaryPill : null}
            onSelectReplayCase={lab.handleSelectReplayCase}
            onImportCaseRequest={() => lab.setTransferModal('import')}
            onResetTutorialCase={lab.handleResetTutorialCase}
            playing={lab.playing}
            onPlayPause={lab.onPlayPause}
            onStepBack={() => lab.onJumpToStep(lab.stepIndex - 1)}
            onStep={() => lab.onJumpToStep(lab.stepIndex + 1)}
            onReset={lab.resetPlayback}
            speed={lab.speed}
            onSpeedChange={lab.setSpeed}
            stepIndex={lab.stepIndex}
            stepCount={lab.stepCount}
            currentEvent={lab.currentEvent}
            disabled={lab.stepCount === 0}
          />
        </CanvasWorkspace>
      </main>
      <SplitHandle
        ariaLabel={messages.splitPane.inspectorHandleLabel}
        hint={messages.splitPane.resizeHint}
        value={lab.paneWidths.inspector}
        min={MIN_INSPECTOR_WIDTH}
        max={MAX_INSPECTOR_WIDTH}
        defaultValue={DEFAULT_INSPECTOR_WIDTH}
        side="right"
        onChange={(inspector) => lab.setPaneWidths((current) => ({ ...current, inspector }))}
      />
      <div className="app-pane app-pane--inspector" id="workspace-inspector" data-active={lab.pane === 'inspector'}>
        <RightInspector
          mode={apiMode ?? 'demo'}
          client={client}
          graph={lab.graph}
          selectedNodeId={lab.selection.nodeId}
          selectedEdgeId={lab.selection.edgeId}
          onUpdateNode={lab.onUpdateNode}
          onUpdateEdge={lab.onUpdateEdge}
          trace={lab.trace}
          stepIndex={lab.stepIndex}
          onJumpToStep={lab.onJumpToStep}
          onToast={onToast}
        />
      </div>
      <QuickStartModal
        open={active && lab.guideOpen}
        onClose={() => lab.setGuideOpen(false)}
        completedSteps={lab.completedGuideSteps}
        dontShowAgain={lab.dontShowGuide}
        onDontShowAgainChange={lab.onDontShowGuideChange}
        onTryStarter={lab.onGuideTryStarter}
        onWatchReplay={lab.onGuideWatchReplay}
        onInspectWorker={lab.onGuideInspectWorker}
        onStartTour={lab.onStartTour}
      />
      <ImportTransferModal
        open={active && lab.transferModal === 'import'}
        onClose={lab.closeTransfer}
        onApplyRecipe={lab.handleApplyRecipe}
        onLoadCase={lab.handleLoadCase}
        canvasDirty={lab.canvasDirty}
      />
      <ExportRecipeModal
        open={active && lab.transferModal === 'export-recipe'}
        onClose={lab.closeTransfer}
        graph={lab.graph}
        buildShareUrl={(recipe) => buildShareUrl(recipe, window.location.href)}
        onToast={onToast}
      />
      {active && lab.tourState.open && (
        <GuidedTourOverlay
          steps={lab.tourState.steps}
          stepIndex={lab.tourState.stepIndex}
          onStepChange={(stepIndex) => lab.setTourState((current) => ({ ...current, stepIndex }))}
          onClose={lab.onCloseTour}
          onRequirePane={lab.onRequirePane}
        />
      )}
    </div>
  );
}
