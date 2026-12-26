import useEmblaCarousel from 'embla-carousel-react';
import { ChevronLeft, Pause, Play } from 'lucide-react';
import { useEffect, useLayoutEffect, useState, useSyncExternalStore, type KeyboardEvent } from 'react';
import { useI18n } from '../../i18n';
import { useReducedMotion } from '../../lib/motion';
import { IconButton } from '../ui/IconButton';
import { GuidedFlowDiagram, RelayPipelineDiagram, SandboxGuardDiagram } from './TutorialDiagrams';

const DIAGRAMS = [RelayPipelineDiagram, GuidedFlowDiagram, SandboxGuardDiagram] as const;

const COPY = {
  en: {
    previous: 'Previous card',
    next: 'Next card',
    pause: 'Stop turning automatically',
    play: 'Turn automatically',
    position: (page: number, total: number, title: string) => `Card ${page} of ${total}, ${title}`,
  },
  zh: {
    previous: '上一张',
    next: '下一张',
    pause: '暂停自动翻页',
    play: '自动翻页',
    position: (page: number, total: number, title: string) => `第 ${page} 张，共 ${total} 张，${title}`,
  },
};

/** 示意图放不下时在卡片里横向滚动，横向的手势和方向键留给它。 */
function scrollsInside(target: Element) {
  const diagram = target.closest('figure > div');
  return !!diagram && diagram.scrollWidth > diagram.clientWidth;
}

/** 鼠标按在文字上是选字，按在示意图和空白处才是拖动。触屏选字靠长按，不用区分。 */
export function startsDrag(event: MouseEvent | TouchEvent) {
  const target = event.target as Element;
  if (scrollsInside(target)) return false;
  if (!('offsetX' in event)) return true;
  // 按在卡片的滚动条上时，目标也是卡片。
  if (target.matches('section')) return event.offsetX < target.clientWidth;
  return !target.closest('h3, p, ul, figcaption');
}

const OPTIONS: Parameters<typeof useEmblaCarousel>[0] = {
  loop: true,
  watchDrag: (_api, event) => startsDrag(event),
  // 弹窗关上后宽度是 0，按它重新计算会丢掉当前翻到的位置。
  watchResize: (api) => api.rootNode().offsetWidth > 0,
};

function onVisibilityChange(notify: () => void) {
  document.addEventListener('visibilitychange', notify);
  return () => document.removeEventListener('visibilitychange', notify);
}

/** 翻页器随页签卸载，是否自动翻页由外面记着。 */
export function TutorialPager({ playing, onPlayingChange }: { playing: boolean; onPlayingChange(playing: boolean): void }) {
  const { locale, messages } = useI18n();
  const reduced = useReducedMotion();
  const [viewRef, api] = useEmblaCarousel(OPTIONS);
  const [index, setIndex] = useState(0);
  const [inside, setInside] = useState(false);
  const [held, setHeld] = useState(false);
  const copy = COPY[locale];
  const chapters = messages.quickStart.tutorialChapters;
  // 样式动画在后台照样走，不停下来的话，一回来就翻走了。
  const away = useSyncExternalStore(onVisibilityChange, () => document.hidden);
  const auto = playing && !reduced && !away;

  useEffect(() => {
    if (!api) return;
    const select = () => setIndex(api.selectedScrollSnap());
    // embla 用脚本逐帧驱动，全局的减少动效样式管不到，松手后直接到位。
    const settle = () => { if (reduced) api.scrollTo(api.selectedScrollSnap(), true); };
    api.on('select', select).on('pointerUp', settle);
    return () => { api.off('select', select).off('pointerUp', settle); };
  }, [api, reduced]);

  useEffect(() => {
    // 用鼠标点开页签后焦点移到卡片上，方向键马上能用。用键盘打开时焦点留在页签上。
    if (api && !document.querySelector(':focus-visible')) api.slideNodes()[0].focus({ preventScroll: true });
  }, [api]);

  useLayoutEffect(() => {
    // 翻走的那张变成 inert，焦点留在里面就丢了，移到新的一张。
    if (api?.containerNode().contains(document.activeElement)) api.slideNodes()[index].focus({ preventScroll: true });
  }, [api, index]);

  // 量不到尺寸的环境里 embla 跑不起来，三张纵向排开。
  const paged = typeof ResizeObserver !== 'undefined';
  const cards = chapters.map((chapter, card) => {
    const Diagram = DIAGRAMS[card];
    return (
      <section
        key={card}
        className="quick-start__tutorial-card"
        role="group"
        aria-label={chapter.title}
        tabIndex={paged ? 0 : undefined}
        inert={paged && card !== index}
      >
        <h3 className="m-0 text-lg font-semibold text-text-strong">{chapter.title}</h3>
        <p className="m-0 text-xs leading-relaxed text-muted-foreground">{chapter.summary}</p>
        {Diagram && <Diagram />}
        <ul className="quick-start__tutorial-points">
          {chapter.points.map((point) => (
            <li key={point}>{point}</li>
          ))}
        </ul>
      </section>
    );
  });
  if (!paged) return <div className="quick-start__tutorial-grid">{cards}</div>;

  function onKeyDown(event: KeyboardEvent) {
    // 加了修饰键的方向键另有用途：前进后退、扩大选中的文字。
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (scrollsInside(event.target as Element)) return;
    event.preventDefault();
    if (event.key === 'ArrowLeft') api?.scrollPrev(reduced);
    else api?.scrollNext(reduced);
  }

  return (
    <div
      className="tutorial-pager"
      role="group"
      aria-label={messages.quickStart.tabTutorial}
      data-auto={auto || undefined}
      data-held={held || undefined}
      onKeyDown={onKeyDown}
      onFocus={({ target }) => setInside(!target.closest('.tutorial-pager__play'))}
      onBlur={() => setInside(false)}
    >
      <div
        className="tutorial-pager__view"
        ref={viewRef}
        // 不用 :hover：点开教程时卡片常常正好出现在鼠标下面，没动过鼠标就不算。
        onPointerMove={() => setHeld(true)}
        onWheel={() => setHeld(true)}
        onPointerLeave={() => setHeld(false)}
        onPointerDown={(event) => {
          // 手指没有悬停，碰过卡片就不再自己翻，免得读到一半被翻走。
          if (event.pointerType === 'touch') onPlayingChange(false);
          if (event.pointerType === 'touch' || !startsDrag(event.nativeEvent)) return;
          // 空白处设了不可选，按下去浏览器不会取消已选中的文字。
          getSelection()?.removeAllRanges();
          // 拖出弹窗再松手，点击会落在遮罩上把弹窗关掉。捕获指针后仍算在卡片上。
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
      >
        <div className="tutorial-pager__track">{cards}</div>
      </div>
      {/* 停留时间就是当前圆点上进度走完的时间，走完翻到下一张。 */}
      <div className="tutorial-pager__nav" onAnimationEnd={({ animationName }) => { if (animationName === 'tutorial-dwell') api?.scrollNext(); }}>
        <IconButton size="icon-sm" aria-label={copy.previous} onClick={() => api?.scrollPrev(reduced)}>
          <ChevronLeft size={16} aria-hidden="true" />
        </IconButton>
        {chapters.map(({ title }, card) => (
          <button
            key={card}
            type="button"
            className="tutorial-pager__dot"
            aria-label={title}
            aria-current={card === index || undefined}
            onClick={() => api?.scrollTo(card, reduced)}
          />
        ))}
        <IconButton size="icon-sm" aria-label={copy.next} onClick={() => api?.scrollNext(reduced)}>
          <ChevronLeft className="rotate-180" size={16} aria-hidden="true" />
        </IconButton>
        {!reduced && (
          <IconButton size="icon-sm" className="tutorial-pager__play" aria-label={playing ? copy.pause : copy.play} onClick={() => onPlayingChange(!playing)}>
            {playing ? <Pause size={14} aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}
          </IconButton>
        )}
      </div>
      {/* 自己翻页时不播报，焦点在里面时才报翻到第几张。 */}
      <p className="sr-only" role="status" aria-live={auto && !inside ? 'off' : 'polite'}>{copy.position(index + 1, chapters.length, chapters[index].title)}</p>
    </div>
  );
}
