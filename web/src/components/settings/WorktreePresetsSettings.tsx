import './WorktreePresetsSettings.css';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { BatonApiClient, WorktreePresetsResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { notifyLandingData } from '../../lib/locationLanding';
import { sameWorkspace } from '../../lib/workspaceEvents';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { SettingsGroup, SettingsLoadState, SettingsRow, useMounted } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

export interface WorktreePresetsSettingsProps {
  locale?: Locale;
  client: Pick<BatonApiClient, 'getWorktreePresets' | 'updateWorktreePresets'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Parse newline- or comma-separated relative paths into a deduplicated list. */
export function parsePresetPathList(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(/[\r\n,]+/)) {
    const cleaned = part.trim();
    if (!cleaned || seen.has(cleaned)) continue;
    seen.add(cleaned);
    out.push(cleaned);
  }
  return out;
}

function mergeUniquePaths(base: readonly string[], extras: readonly string[]): string[] {
  const seen = new Set<string>(base);
  const out = [...base];
  for (const item of extras) {
    if (seen.has(item)) continue;
    seen.add(item);
    out.push(item);
  }
  return out;
}

function normalizePresetsResponse(raw: WorktreePresetsResponse | undefined): WorktreePresetsResponse | undefined {
  if (!raw || !Array.isArray(raw.shared_dirs) || !Array.isArray(raw.copy_files)) return undefined;
  return {
    ...raw,
    effective_shared_dirs: Array.isArray(raw.effective_shared_dirs) ? raw.effective_shared_dirs : [],
    candidates: {
      shared_dirs: Array.isArray(raw.candidates?.shared_dirs) ? raw.candidates.shared_dirs : [],
      copy_files: Array.isArray(raw.candidates?.copy_files) ? raw.candidates.copy_files : [],
    },
    missing_shared_dirs: Array.isArray(raw.missing_shared_dirs) ? raw.missing_shared_dirs : [],
    missing_copy_files: Array.isArray(raw.missing_copy_files) ? raw.missing_copy_files : [],
    editable_venv_warnings: Array.isArray(raw.editable_venv_warnings) ? raw.editable_venv_warnings : [],
  };
}

/** Project [worktree] preset controls (shared_dirs junctions and copy_files test configs). */
export function WorktreePresetsSettings({ locale: requestedLocale, client, onToast }: WorktreePresetsSettingsProps) {
  const context = useI18n();
  const locale = requestedLocale ?? context.locale;
  const messages = MESSAGES[locale];
  const copy = messages.projectDefaults.worktreePresets;
  const fieldId = useId();
  const project = readProjectCache(client);
  const initialData = normalizePresetsResponse(project.worktreePresets);
  const [data, setData] = useState<WorktreePresetsResponse | undefined>(() => initialData);
  const [sharedDraft, setSharedDraft] = useState(() => (initialData?.shared_dirs ?? []).join('\n'));
  const [copyDraft, setCopyDraft] = useState(() => (initialData?.copy_files ?? []).join('\n'));
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const seeded = useRef(Boolean(initialData));
  const mounted = useMounted();
  const seqRef = useRef(0);
  const prevClient = useRef(client);
  const workspaceRef = useRef(initialData?.workspace ?? null);

  useEffect(() => {
    let active = true;
    if (prevClient.current !== client) {
      prevClient.current = client;
      seqRef.current += 1;
      inFlight.current = false;
      setSaving(false);
      const cached = normalizePresetsResponse(readProjectCache(client).worktreePresets);
      workspaceRef.current = cached?.workspace ?? null;
      setData(cached);
      setSharedDraft((cached?.shared_dirs ?? []).join('\n'));
      setCopyDraft((cached?.copy_files ?? []).join('\n'));
      seeded.current = Boolean(cached);
    }
    setFailed(false);
    void refreshProjectCache(client, 'worktreePresets', () => client.getWorktreePresets()).then(
      () => {
        if (!active) return;
        const fresh = normalizePresetsResponse(readProjectCache(client).worktreePresets);
        if (!fresh) {
          if (!seeded.current) setFailed(true);
          return;
        }
        const workspaceChanged = !sameWorkspace(workspaceRef.current, fresh.workspace ?? null);
        workspaceRef.current = fresh.workspace ?? null;
        if (workspaceChanged) {
          seeded.current = false;
        }
        setData(fresh);
        if (!seeded.current) {
          setSharedDraft(fresh.shared_dirs.join('\n'));
          setCopyDraft(fresh.copy_files.join('\n'));
          seeded.current = true;
        }
      },
      () => {
        if (active && !normalizePresetsResponse(readProjectCache(client).worktreePresets)) setFailed(true);
      },
    );
    return () => { active = false; };
  }, [client, attempt]);

  useEffect(() => { notifyLandingData(); }, [data, failed]);

  const parsedShared = useMemo(() => parsePresetPathList(sharedDraft), [sharedDraft]);
  const parsedCopy = useMemo(() => parsePresetPathList(copyDraft), [copyDraft]);

  const unappliedCandidates = useMemo(() => {
    if (!data) return false;
    const hasCandidates = data.candidates.shared_dirs.length > 0 || data.candidates.copy_files.length > 0;
    if (!hasCandidates) return false;
    if (!data.explicit) return true;
    const sharedSet = new Set(parsedShared);
    const copySet = new Set(parsedCopy);
    return data.candidates.shared_dirs.some((item) => !sharedSet.has(item))
      || data.candidates.copy_files.some((item) => !copySet.has(item));
  }, [data, parsedCopy, parsedShared]);

  async function savePresets(sharedDirs: string[], copyFiles: string[], successMessage: string): Promise<boolean> {
    if (inFlight.current) return false;
    const seq = seqRef.current;
    const targetClient = client;
    const snapshot = project;
    inFlight.current = true;
    setSaving(true);
    try {
      const updated = await targetClient.updateWorktreePresets(
        { shared_dirs: sharedDirs, copy_files: copyFiles },
        data?.workspace,
      );
      const written = writeProjectCache(targetClient, snapshot, 'worktreePresets', updated);
      if (!written || seq !== seqRef.current || !mounted.current) {
        return false;
      }
      const normalized = normalizePresetsResponse(updated) ?? updated;
      workspaceRef.current = normalized.workspace ?? null;
      setData(normalized);
      setSharedDraft(normalized.shared_dirs.join('\n'));
      setCopyDraft(normalized.copy_files.join('\n'));
      seeded.current = true;
      onToast(successMessage, 'ok');
      return true;
    } catch (error) {
      if (seq === seqRef.current && mounted.current) {
        onToast(error instanceof Error ? error.message : String(error), 'err');
      }
      return false;
    } finally {
      if (seq === seqRef.current) {
        inFlight.current = false;
        if (mounted.current) setSaving(false);
      }
    }
  }

  const sharedSave = useSettingsForm({
    dirty: data !== undefined && (parsedShared.join('\n') !== data.shared_dirs.join('\n') || parsedCopy.join('\n') !== data.copy_files.join('\n')),
    save: () => savePresets(parsedShared, parsedCopy, copy.saved),
    discard: () => { setSharedDraft((data?.shared_dirs ?? []).join('\n')); setCopyDraft((data?.copy_files ?? []).join('\n')); },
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
                    onClick={() => void savePresets(
                      mergeUniquePaths(parsedShared, data.candidates.shared_dirs),
                      mergeUniquePaths(parsedCopy, data.candidates.copy_files),
                      copy.applySuccess,
                    )}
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
            <SettingsRow
              stacked
              htmlFor={`${fieldId}-shared`}
              label={copy.sharedDirsLabel}
              description={copy.sharedDirsHelp}
            >
              <Textarea
                id={`${fieldId}-shared`}
                className="worktree-presets__field"
                data-worktree-shared-dirs="true"
                value={sharedDraft}
                disabled={saving}
                placeholder=".venv&#10;web/node_modules"
                onChange={(event) => setSharedDraft(event.currentTarget.value)}
              />
            </SettingsRow>
            <SettingsRow
              stacked
              htmlFor={`${fieldId}-copy`}
              label={copy.copyFilesLabel}
              description={(
                <>
                  <span>{copy.copyFilesHelp}</span>
                  <span className="worktree-presets__security" data-worktree-copy-security-note="true">
                    {' '}{copy.copyFilesSecurityNote}
                  </span>
                </>
              )}
            >
              <Textarea
                id={`${fieldId}-copy`}
                className="worktree-presets__field"
                data-worktree-copy-files="true"
                value={copyDraft}
                disabled={saving}
                placeholder=".env.test&#10;config/local.test.json"
                onChange={(event) => setCopyDraft(event.currentTarget.value)}
              />
            </SettingsRow>
            {!sharedSave && <div className="worktree-presets__actions">
              <Button
                variant="outline"
                data-worktree-save="true"
                disabled={saving}
                onClick={() => void savePresets(parsedShared, parsedCopy, copy.saved)}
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
