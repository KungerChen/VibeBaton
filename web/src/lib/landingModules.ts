import * as blueprintSetup from '../components/blueprint/BlueprintSetupLanding';
import * as bottomDock from '../components/guided/BottomDock';
import * as guidedSignOff from '../components/guided/GuidedSignOffPanel';
import * as guidedWorkbench from '../components/guided/GuidedWorkbench';
import * as labHost from '../components/lab/LabHost';
import * as settingsCentre from '../components/settings/SettingsCentre';
import * as overlays from './overlayLanding';

export const LANDING_MODULES = [
  blueprintSetup,
  settingsCentre,
  guidedWorkbench,
  guidedSignOff,
  bottomDock,
  labHost,
  overlays,
] as const satisfies readonly { LANDING_IDS: readonly string[] }[];
