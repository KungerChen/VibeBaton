import './WorktreePresetsSettings.css';
import { useEffect, useId, useMemo, useState, type ComponentProps, type ReactNode } from 'react';
import type { BatonApiClient, WorktreePresetsResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { notifyLandingData } from '../../lib/locationLanding';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';
import { hasPresetSuggestions, readProjectCache, useWorktreePresets } from './projectCache';

export interface WorktreePresetsSettingsProps {
  locale?: Locale;
  client: Pick<BatonApiClient, 'getWorktreePresets' | 'updateWorktreePresets'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Parse newline- or comma-separated relative paths into a deduplicated list. */
export function parsePresetPathList(raw: string): string[] {
  return [...new Set(raw.split(/[\r\n,]+/).map(part => part.trim()).filter(Boolean))];
}

function PresetField({ label, description, ...field }: ComponentProps<typeof Textarea> & { label: string; description: ReactNode }) {
  return (
    <SettingsRow stacked htmlFor={field.id} label={label} description={description}>
      <Textarea {...field} className="worktree-presets__field" />
    </SettingsRow>
  );
}

/** Project [worktree] preset controls (shared_dirs junctions and copy_files test configs). */
export function WorktreePresetsSettings({ locale: requestedLocale, client, onToast }: WorktreePresetsSettingsProps) {
  const { locale } = useI18n();
  const copy = MESSAGES[requestedLocale ?? locale].projectDefaults.worktreePresets;
  const fieldId = useId();
  const project = readProjectCache(client);
  const [attempt, setAttempt] = useState(0);
  const { data, failed, saving, save } = useWorktreePresets(client, undefined, attempt);
  const [edits, setEdits] = useState<{ base: WorktreePresetsResponse; shared?: string; files?: string }>();
  const base = edits?.base ?? data;
  const sharedDraft = edits?.shared ?? base?.shared_dirs.join('\n') ?? '';
  const copyDraft = edits?.files ?? base?.copy_files.join('\n') ?? '';
  const parsedShared = useMemo(() => parsePresetPathList(sharedDraft), [sharedDraft]);
  const parsedCopy = useMemo(() => parsePresetPathList(copyDraft), [copyDraft]);
  const draft = { shared_dirs: parsedShared, copy_files: parsedCopy };
  const unappliedCandidates = hasPresetSuggestions(data, draft);

  const discard = () => setEdits(undefined);
  function edit(field: 'shared' | 'files', value: string) {
    if (base) setEdits(previous => ({ ...previous, base, [field]: value }));
  }

  useEffect(discard, [project, data?.workspace.path, data?.workspace.generation]);

  useEffect(() => { notifyLandingData(); }, [data, failed]);

  async function savePresets(apply = false) {
    try {
      if (!await save(apply, draft, base)) return false;
      discard();
      onToast(apply ? copy.applySuccess : copy.saved, 'ok');
      return true;
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
      return false;
    }
  }

  const sharedSave = useSettingsForm({
    dirty: data !== undefined && (parsedShared.join('\n') !== data.shared_dirs.join('\n') || parsedCopy.join('\n') !== data.copy_files.join('\n')),
    save: savePresets,
    discard,
  });
  const missingPaths = data ? [...data.missing_shared_dirs, ...data.missing_copy_files] : [];

  return (
    <div className="worktree-presets" data-worktree-presets="true">
      <SettingsGroup
        id="settings-worktree-presets"
        loading={!data && !failed}
        title={copy.title}
        scope="project"
        note={copy.note}
      >
        {!data && <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt((count) => count + 1)} />}
        {data && (
          <>
            {!data.explicit && data.effective_shared_dirs.length > 0 && (
              <p className="worktree-presets__banner" data-worktree-legacy-note="true">
                {copy.legacyFallbackNote}
              </p>
            )}
            {(data.candidates.shared_dirs.length > 0 || data.candidates.copy_files.length > 0) && (
              <div className="worktree-presets__banner" data-worktree-candidates="true">
                <div className="worktree-presets__candidates">
                  <span>{copy.candidatesLabel}</span>
                  <span className="worktree-presets__code-list">
                    {[...data.candidates.shared_dirs, ...data.candidates.copy_files].map((item) => (
                      <code key={item}>{item}</code>
                    ))}
                  </span>
                </div>
                {unappliedCandidates && (
                  <Button
                    variant="outline"
                    size="sm"
                    data-worktree-apply-detected="true"
                    disabled={saving}
                    onClick={() => void savePresets(true)}
                  >
                    {copy.applyRecommended}
                  </Button>
                )}
              </div>
            )}
            {data.editable_venv_warnings.length > 0 && (
              <p className="worktree-presets__banner worktree-presets__banner--warn" role="status" data-worktree-editable-warning="true">
                {copy.editableVenvWarning(data.editable_venv_warnings.map((w) => w.venv_dir).join(', '))}
              </p>
            )}
            {missingPaths.length > 0 && (
              <p className="worktree-presets__banner worktree-presets__banner--warn" role="status" data-worktree-missing-warning="true">
                {copy.missingPathsWarning(missingPaths.join(', '))}
              </p>
            )}
            <PresetField
              id={`${fieldId}-shared`}
              label={copy.sharedDirsLabel}
              description={copy.sharedDirsHelp}
              data-worktree-shared-dirs="true"
              value={sharedDraft}
              disabled={saving}
              placeholder=".venv&#10;web/node_modules"
              onChange={(event) => edit('shared', event.currentTarget.value)}
            />
            <PresetField
              id={`${fieldId}-copy`}
              label={copy.copyFilesLabel}
              description={(
                <>
                  <span>{copy.copyFilesHelp}</span>
                  <span className="worktree-presets__security" data-worktree-copy-security-note="true">
                    {' '}{copy.copyFilesSecurityNote}
                  </span>
                </>
              )}
              data-worktree-copy-files="true"
              value={copyDraft}
              disabled={saving}
              placeholder=".env.test&#10;config/local.test.json"
              onChange={(event) => edit('files', event.currentTarget.value)}
            />
            {!sharedSave && <div className="worktree-presets__actions">
              <Button
                variant="outline"
                data-worktree-save="true"
                disabled={saving}
                onClick={() => void savePresets()}
              >
                {saving ? copy.saving : copy.save}
              </Button>
            </div>}
          </>
        )}
      </SettingsGroup>
    </div>
  );
}
