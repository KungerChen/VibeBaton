import { sameWorkspace, type WorkspaceIdentity } from './workspaceEvents';

const CARRY_IN = 'vibebaton:blueprint-carry-in';

/** Offers text to the open blueprint; false when no blueprint of that workspace took it. */
export function dispatchBlueprintCarryIn(text: string, workspace: WorkspaceIdentity): boolean {
  return !window.dispatchEvent(new CustomEvent(CARRY_IN, { cancelable: true, detail: { text, workspace } }));
}

export function subscribeBlueprintCarryIn(workspace: WorkspaceIdentity, receive: (text: string) => void): () => void {
  const handle = (event: Event) => {
    const { detail } = event as CustomEvent<{ text: string; workspace: WorkspaceIdentity }>;
    if (!sameWorkspace(detail.workspace, workspace)) return;
    receive(detail.text);
    event.preventDefault();
  };
  window.addEventListener(CARRY_IN, handle);
  return () => window.removeEventListener(CARRY_IN, handle);
}
