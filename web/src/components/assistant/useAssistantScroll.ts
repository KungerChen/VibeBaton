import { useCallback, useEffect, useRef, useState } from 'react';

const BOTTOM_THRESHOLD = 28;
const READING_MARGIN = 64;

export function useAssistantScroll(reducedMotion = false) {
  const viewport = useRef<HTMLDivElement>(null);
  const transcript = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  const programmaticTop = useRef<number | null>(null);
  const smoothTarget = useRef<number | null>(null);
  const [navigation, setNavigation] = useState({ previous: false, latest: false });

  function setScrollTop(body: HTMLDivElement, top: number) {
    smoothTarget.current = null;
    body.scrollTop = top;
    programmaticTop.current = body.scrollTop;
  }

  function scrollExplicitly(body: HTMLDivElement, top: number) {
    const bounded = Math.max(0, Math.min(top, body.scrollHeight - body.clientHeight));
    if (reducedMotion || typeof body.scrollTo !== 'function' || Math.abs(body.scrollTop - bounded) < 1) {
      setScrollTop(body, bounded);
    } else {
      smoothTarget.current = bounded;
      body.scrollTo({ top: bounded, behavior: 'smooth' });
    }
  }

  function previousTarget(body: HTMLDivElement): number {
    const readingLine = body.getBoundingClientRect().top + body.clientHeight - READING_MARGIN;
    const ends = transcript.current?.querySelectorAll('[data-turn-end]');
    const previous = ends && Array.from(ends).reverse().find((marker) => marker.getBoundingClientRect().bottom < readingLine - 4);
    return previous ? Math.max(0, body.scrollTop + previous.getBoundingClientRect().bottom - readingLine) : 0;
  }

  function updateNavigation(body: HTMLDivElement) {
    const previous = body.scrollTop > 24;
    const latest = body.scrollHeight - body.scrollTop - body.clientHeight > BOTTOM_THRESHOLD;
    setNavigation((state) => state.previous === previous && state.latest === latest ? state : { previous, latest });
  }

  useEffect(() => {
    const body = viewport.current;
    const contents = transcript.current;
    if (!body || !contents) return;
    let lastTop = body.scrollTop;
    let lastMax = body.scrollHeight - body.clientHeight;
    const layoutClamped = () => {
      const max = body.scrollHeight - body.clientHeight;
      return max < lastMax && lastTop > max && body.scrollTop === Math.max(0, max);
    };
    const measure = () => {
      lastTop = body.scrollTop;
      lastMax = body.scrollHeight - body.clientHeight;
      updateNavigation(body);
    };
    const onScroll = () => {
      if (smoothTarget.current !== null) {
        if (Math.abs(body.scrollTop - smoothTarget.current) < 1) {
          smoothTarget.current = null;
          programmaticTop.current = body.scrollTop;
        }
      } else if (!layoutClamped() && body.scrollTop !== programmaticTop.current) {
        programmaticTop.current = null;
        pinned.current = body.scrollHeight - body.scrollTop - body.clientHeight <= BOTTOM_THRESHOLD;
      }
      measure();
    };
    const onResize = () => {
      if (pinned.current && (smoothTarget.current === null || body.scrollHeight - body.clientHeight !== smoothTarget.current)) {
        setScrollTop(body, body.scrollHeight);
      } else if (layoutClamped()) programmaticTop.current = body.scrollTop;
      measure();
    };
    const interruptScroll = (event: Event) => {
      if (smoothTarget.current === null) return;
      if (event.type === 'keydown' && !['ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown', ' '].includes((event as KeyboardEvent).key)) return;
      setScrollTop(body, body.scrollTop);
    };
    body.addEventListener('scroll', onScroll, { passive: true });
    body.addEventListener('wheel', interruptScroll, { passive: true });
    body.addEventListener('pointerdown', interruptScroll, { passive: true });
    body.addEventListener('keydown', interruptScroll);
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(onResize);
    resize?.observe(body);
    resize?.observe(contents);
    onResize();
    return () => {
      resize?.disconnect();
      body.removeEventListener('scroll', onScroll);
      body.removeEventListener('wheel', interruptScroll);
      body.removeEventListener('pointerdown', interruptScroll);
      body.removeEventListener('keydown', interruptScroll);
    };
  }, []);

  useEffect(() => {
    const body = viewport.current;
    if (reducedMotion && body && smoothTarget.current !== null) setScrollTop(body, smoothTarget.current);
  }, [reducedMotion]);

  function scrollToLatest(animate = false) {
    const body = viewport.current;
    if (!body) return;
    pinned.current = true;
    if (animate) scrollExplicitly(body, body.scrollHeight);
    else setScrollTop(body, body.scrollHeight);
    updateNavigation(body);
  }

  function jumpToPrevious() {
    const body = viewport.current;
    if (!body) return;
    const top = previousTarget(body);
    pinned.current = false;
    scrollExplicitly(body, top);
    updateNavigation(body);
  }

  function locateDivider() {
    const body = viewport.current;
    if (!body) return;
    const markers = transcript.current?.querySelectorAll('[data-context-divider="compacted"]');
    const divider = markers?.[markers.length - 1];
    if (!divider) return;
    pinned.current = false;
    const box = divider.getBoundingClientRect();
    const top = body.scrollTop + box.top - body.getBoundingClientRect().top - (body.clientHeight - box.height) / 2;
    scrollExplicitly(body, top);
    updateNavigation(body);
  }

  const keepReading = useCallback(() => { pinned.current = false; }, []);

  return {
    viewport, transcript, navigation, scrollToLatest, jumpToPrevious, locateDivider, keepReading,
  };
}
