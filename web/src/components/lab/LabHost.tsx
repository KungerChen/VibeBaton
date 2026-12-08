import './LabHost.css';
import '../RecipeTransferModals.css';
import { useEffect, useRef, type CSSProperties, type ReactNode } from 'react';
import { buildShareUrl } from '../../engine/shareUrl';
import { useI18n } from '../../i18n';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from '../../lib/locationLanding';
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

export const LANDING_IDS = ['lab.guide', 'lab.import', 'lab.export', 'lab.tour'] as const;
type LabLandingId = (typeof LANDING_IDS)[number];

export type LabLandingState = Pick<
  ReturnType<typeof useLabState>,
  'guideOpen' | 'setGuideOpen' | 'transferModal' | 'setTransferModal' | 'tourState' | 'onStartTour'
>;

const LANDING_DIALOGS: Record<LabLandingId, string> = {
  'lab.guide': '.quick-start',
  'lab.import': '.transfer-import-body',
  'lab.export': '.transfer-export-recipe-content',
  'lab.tour': '.guided-tour__popover',
};

/** One action per navigation request; the route object identifies the request across retries and remounts. */
const issuedLandings = new WeakMap<object, Set<LabLandingId>>();

function issueLandingActionOnce(id: LabLandingId, route: object, lab: LabLandingState): void {
  const issued = issuedLandings.get(route) ?? new Set<LabLandingId>();
  if (issued.has(id)) return;
  issued.add(id);
  issuedLandings.set(route, issued);
  switch (id) {
    case 'lab.guide': lab.setGuideOpen(true); break;
    case 'lab.import': lab.setTransferModal('import'); break;
    case 'lab.export': lab.setTransferModal('export-recipe'); break;
    case 'lab.tour': lab.onStartTour(); break;
  }
}

function landingRoot(id: LabLandingId): Element | null {
  if (typeof document === 'undefined') return null;
  const content = document.querySelector(LANDING_DIALOGS[id]);
  if (!content) return null;
  const dialog = content.closest('dialog');
  // QuickStartModal keeps its body mounted while the dialog is closed.
  if (dialog?.open === false) return null;
  return dialog ?? content;
}

function highlightLandingRoot(id: LabLandingId): boolean {
  const root = landingRoot(id);
  if (!root) return false;
  highlightElement(root);
  return true;
}

/**
 * Register the four Lab landings. Each navigation request issues its action once, even when the
 * target is already open; data notifications only wait for the dialog root and highlight it.
 */
export function registerLabLandings(getLab: () => LabLandingState): () => void {
  const unregister = LANDING_IDS.map((id) => registerLanding(id, ({ route }): LandingResult => {
    issueLandingActionOnce(id, route, getLab());
    return highlightLandingRoot(id) ? 'done' : 'pending';
  }));
  return () => unregister.forEach((cancel) => cancel());
}

interface LabHostProps extends Omit<LabStateOptions, 'locale'> {
  onLaunchWithLineup?: (handoff: LabLineupHandoff) => void;
  renderHeader(options: { graphName: string; replayActive: boolean; onOpenGuide(): void }): ReactNode;
}

export function LabHost({ client, active, apiMode, sharedRecipeHash, onToast, onLaunchWithLineup, renderHeader }: LabHostProps) {
  const { locale, messages } = useI18n();
  const lab = useLabState({ client, active, apiMode, locale, sharedRecipeHash, onToast });
  const latestLab = useRef(lab);
  useEffect(() => { latestLab.current = lab; });
  useEffect(() => registerLabLandings(() => latestLab.current), []);
  useEffect(() => {
    // A landing that opened a dialog stays pending until the next commit renders its root.
    notifyLandingData();
  }, [lab.guideOpen, lab.transferModal, lab.tourState.open]);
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
            validationFailed={lab.validation?.valid === false}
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
