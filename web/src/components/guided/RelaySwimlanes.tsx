import './RelaySwimlanes.css';
import type { RelayTimelineCall, RelayTimelineResponse } from '../../api/client';
import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderModel, translateRole } from '../../i18n/presets';

export type { RelayTimelineResponse } from '../../api/client';

const MIN_BAR_PERCENT = 1.5;

type PositionedBar = { call: RelayTimelineCall; left: number; width: number };

function positionBars(bars: RelayTimelineCall[], range: NonNullable<RelayTimelineResponse['range']>) {
  const span = range.end - range.start || 1;
  const tracks: PositionedBar[][] = [];
  for (const call of [...bars].sort((a, b) => a.start - b.start)) {
    const left = Math.max(0, Math.min(100 - MIN_BAR_PERCENT, (call.start - range.start) / span * 100));
    const width = Math.min(100 - left, Math.max(MIN_BAR_PERCENT, ((call.end ?? call.start) - call.start) / span * 100));
    const bar = { call, left, width };
    // Concurrent calls share a model lane. Open markers keep their own track for the inline label.
    const track = call.open ? undefined : tracks.find((items) => {
      const last = items[items.length - 1];
      return !last.call.open && last.left + last.width <= left;
    });
    if (track) track.push(bar);
    else tracks.push([bar]);
  }
  return tracks;
}

export function RelaySwimlanes({ locale, timeline }: { locale: Locale; timeline: RelayTimelineResponse }) {
  const { dock, swimlanes: copy } = MESSAGES[locale].guided;
  const { range, lanes } = timeline;
  const clock = new Intl.DateTimeFormat(locale, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
  return (
    <section className="relay-swimlanes" aria-label={copy.aria}>
      {range ? (
        <>
          <p className="relay-swimlanes__summary">{copy.callsSummary(timeline.calls, lanes.length)}</p>
          <div className="relay-swimlanes__chart">
            <div className="relay-swimlanes__axis">
              <div>
                <time>{clock.format(range.start * 1000)}</time>
                {range.end !== range.start && <time>{clock.format(range.end * 1000)}</time>}
              </div>
            </div>
            {lanes.map((lane) => (
              <div key={lane.model} className="relay-swimlanes__lane" data-lane={lane.model}>
                <strong className="relay-swimlanes__model">{formatProviderModel(null, lane.model) || copy.unknownModel}</strong>
                <div className="relay-swimlanes__tracks">
                  {positionBars(lane.bars, range).map((track) => (
                    <div key={track[0].call.event_id}
                      className={track[0].call.open ? 'relay-swimlanes__track relay-swimlanes__track--open' : 'relay-swimlanes__track'}>
                      {track.map(({ call, left, width }) => {
                        const label = [
                          translateRole(call.role, locale), call.task_id ?? call.milestone_id,
                          clock.format(call.start * 1000),
                          call.open ? copy.openEnded : call.duration_sec === null ? null
                            : copy.duration(formatDurationSec(call.duration_sec, locale)),
                          call.status,
                        ].filter(Boolean).join(' · ');
                        return (
                          <span key={call.event_id} className="relay-swimlanes__bar" data-open={call.open ? 'true' : 'false'}
                            role="img" aria-label={label} title={label} style={{ left: `${left}%`, width: `${width}%` }}>
                            {call.open && (
                              <span className="relay-swimlanes__open-label" style={{ transform: `translateX(-${left}%)` }}>
                                {copy.openEnded}
                              </span>
                            )}
                          </span>
                        );
                      })}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </>
      ) : <p className="relay-swimlanes__summary">{dock.noCalls}</p>}
    </section>
  );
}
