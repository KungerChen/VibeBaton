import './ComposerGhostInput.css';
import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react';

const MAX_INPUT_HEIGHT = 120;
const POPUP = '[data-assistant-popup]:not([aria-hidden="true"]):not([hidden])';

export interface ComposerGhostInputProps {
  inputRef: RefObject<HTMLTextAreaElement | null>;
  value: string;
  prediction?: string;
  predictionKey?: string;
  disabled: boolean;
  popupOpen?: boolean;
  label: string;
  placeholder: string;
  hint: string;
  describedBy?: string;
  onChange(text: string): void;
  onFocusChange(focused: boolean): void;
  onSubmit(): void;
}

export function ComposerGhostInput({
  inputRef, value, prediction, predictionKey = prediction, disabled, popupOpen = false, label, placeholder, hint, describedBy,
  onChange, onFocusChange, onSubmit,
}: ComposerGhostInputProps) {
  const hintId = useId();
  const frameRef = useRef<HTMLDivElement>(null);
  const [focused, setFocused] = useState(false);
  const [atEnd, setAtEnd] = useState(true);
  const [surfacePopup, setSurfacePopup] = useState(false);
  const [composing, setComposing] = useState(false);
  const [dismissed, setDismissed] = useState<string>();
  const visible = Boolean(
    focused && atEnd && !disabled && !composing && !popupOpen && !surfacePopup && dismissed !== predictionKey
    && prediction && prediction.startsWith(value) && prediction.length > value.length,
  );

  function checkSelection(input: HTMLTextAreaElement) {
    setAtEnd(input.selectionStart === input.selectionEnd && input.selectionEnd === input.value.length);
  }

  useLayoutEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    sizeInput(input);
    checkSelection(input);
  }, [inputRef, value]);

  useEffect(() => {
    const input = inputRef.current;
    const frame = frameRef.current;
    if (!input || !frame || typeof ResizeObserver === 'undefined') return;
    let width: number | undefined;
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width === width) return;
      width = entry.contentRect.width;
      sizeInput(input);
    });
    observer.observe(frame);
    return () => observer.disconnect();
  }, [inputRef]);

  useEffect(() => {
    if (!focused) return;
    const input = inputRef.current;
    const panel = input?.closest?.('.assistant-panel');
    if (!input) return;
    const syncSelection = () => checkSelection(input);
    const syncPopup = () => setSurfacePopup(Boolean(panel?.querySelector?.(POPUP)));
    syncPopup();
    input.ownerDocument.addEventListener('selectionchange', syncSelection);
    const observer = panel && typeof MutationObserver !== 'undefined' ? new MutationObserver(syncPopup) : null;
    observer?.observe(panel!, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden', 'aria-hidden', 'data-assistant-popup'] });
    return () => {
      input.ownerDocument.removeEventListener('selectionchange', syncSelection);
      observer?.disconnect();
    };
  }, [inputRef, focused]);

  return (
    <div className="assistant-composer-input" ref={frameRef}>
      {visible && (
        <div className="assistant-composer-input__prediction" aria-hidden="true">
          <span className="assistant-composer-input__mirror">
            <span className="assistant-composer-input__prefix">{value}</span>{prediction?.slice(value.length)}
          </span>
          <kbd>Tab</kbd>
        </div>
      )}
      <textarea
        ref={inputRef}
        className="assistant-panel__input"
        value={value}
        rows={1}
        aria-label={label}
        aria-describedby={[describedBy, visible && hintId].filter(Boolean).join(' ') || undefined}
        placeholder={visible ? '' : placeholder}
        data-assistant-ghost={visible ? 'true' : undefined}
        disabled={disabled}
        onFocus={(event) => {
          setFocused(true);
          onFocusChange(true);
          checkSelection(event.currentTarget);
        }}
        onBlur={() => {
          setFocused(false);
          onFocusChange(false);
          setComposing(false);
        }}
        onCompositionStart={() => setComposing(true)}
        onCompositionEnd={(event) => {
          setComposing(false);
          checkSelection(event.currentTarget);
        }}
        onSelect={(event) => checkSelection(event.currentTarget)}
        onChange={(event) => {
          onChange(event.currentTarget.value);
          checkSelection(event.currentTarget);
        }}
        onKeyDown={(event) => {
          if (composing || event.nativeEvent?.isComposing || event.nativeEvent?.keyCode === 229 || event.defaultPrevented) return;
          const input = event.currentTarget;
          if (popupOpen || panelHasPopup(input)) return;
          const canAccept = visible && input.selectionStart === input.selectionEnd && input.selectionEnd === input.value.length;
          if (event.key === 'Escape' && canAccept) {
            event.preventDefault();
            event.stopPropagation();
            setDismissed(predictionKey);
          } else if (event.key === 'Tab' && canAccept && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
            event.preventDefault();
            setDismissed(predictionKey);
            if (prediction) onChange(prediction);
          } else if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            onSubmit();
          }
        }}
      />
      {visible && <span id={hintId} className="assistant-panel__sr-only">{prediction} {hint}</span>}
    </div>
  );
}

function panelHasPopup(input: HTMLTextAreaElement) {
  return Boolean(input.closest?.('.assistant-panel')?.querySelector?.(POPUP));
}

function sizeInput(input: HTMLTextAreaElement) {
  const scrollTop = input.scrollTop;
  input.style.height = 'auto';
  const height = input.scrollHeight;
  input.style.height = `${Math.min(height, MAX_INPUT_HEIGHT)}px`;
  input.style.overflowY = height > MAX_INPUT_HEIGHT ? 'auto' : 'hidden';
  if (height > MAX_INPUT_HEIGHT) input.scrollTop = scrollTop;
}
