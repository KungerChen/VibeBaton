import { useEffect, useId, useLayoutEffect, useState } from 'react';
import { Combobox } from '@base-ui/react/combobox';
import { useChildOverlay } from '../../lib/overlay';
import { Chevron } from '../ui/Chevron';
import '../ui/ModelPicker.css';
import type { ZonePickerProps } from './PickerField';
import './ZonePicker.css';

export default function ZonePicker({ label, text, value, copy, search, disabled, autoFocus, defaultOpen, onChange, ...data }: ZonePickerProps) {
  const [trigger, setTrigger] = useState<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  useEffect(() => { if (defaultOpen) setOpen(true); }, []);
  // Null: the library returns the focus itself, unless Tab has moved it on.
  useChildOverlay(useId(), open, () => setOpen(false), null);
  useLayoutEffect(() => {
    if (!open || !trigger) return;
    // Like Studio's own popovers, it closes once its button has scrolled out of sight.
    trigger.scrollIntoView({ block: 'nearest' });
    const sight = new IntersectionObserver(([{ isIntersecting }]) => { if (!isIntersecting) setOpen(false); });
    sight.observe(trigger);
    return () => sight.disconnect();
  }, [open, trigger]);
  return <Combobox.Root value={value} onValueChange={(next) => onChange(next ?? '')} disabled={disabled} autoHighlight
    open={open} onOpenChange={(next) => { setOpen(next); setQuery(''); }} inputValue={query} onInputValueChange={setQuery}>
    <Combobox.Trigger {...data} ref={setTrigger} autoFocus={autoFocus} aria-label={label} className="picker-field picker-field--zone"><span>{text}</span><Chevron /></Combobox.Trigger>
    <Combobox.Portal container={trigger?.closest('dialog') ?? undefined}>
      <Combobox.Positioner className="zone-picker__positioner" positionMethod="fixed" align="start" sideOffset={4} collisionPadding={8}>
        {/* On Shift+Tab the library goes back to the button but leaves the list open. */}
        <Combobox.Popup aria-label={label} className="ui-popover zone-picker__popup"
          onKeyDown={(event) => { if (event.key === 'Tab' && event.shiftKey) { event.preventDefault(); setOpen(false); } }}>
          {open && <Zones {...{ copy, search, query }} />}
        </Combobox.Popup>
      </Combobox.Positioner>
    </Combobox.Portal>
  </Combobox.Root>;
}

/** Mounts with the popup, so the list is only built once it is wanted. */
function Zones({ copy, search, query }: Pick<ZonePickerProps, 'copy' | 'search'> & { query: string }) {
  const zones = search(query);
  return <div className="zone-picker">
    {/* With no match the library still names a first row as the active one. */}
    <Combobox.Input className="model-picker__search" aria-label={copy.zoneSearch} placeholder={copy.zoneSearch} {...!zones.length && { 'aria-activedescendant': undefined }} />
    <Combobox.Status className="contents">{!zones.length && <p className="model-picker__empty">{copy.zoneNone}</p>}</Combobox.Status>
    <Combobox.List aria-label={copy.zone} className="model-picker__list">
      {zones.map((zone) => <Combobox.Item key={zone.id} value={zone.id} data-zone={zone.id} className="model-picker__option zone-picker__option">
        <span className="model-picker__label">{zone.label}</span><small>{zone.name} · {zone.offset}</small>
      </Combobox.Item>)}
    </Combobox.List>
  </div>;
}
