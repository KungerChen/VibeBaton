import './ui.css';
import { Component, type ReactNode } from 'react';
import type { Locale } from '../../i18n/messages';
import { Button } from './button';

interface PageErrorBoundaryProps {
  locale: Locale;
  /** A page kept mounted while another one shows hides its error too. */
  active?: boolean;
  /** Leaves the failed page; without it the only way on is to reload. */
  onBack?(): void;
  children: ReactNode;
}

/**
 * Catches a page that cannot render. The usual cause is an open tab from before an update:
 * the code chunk it asks for no longer exists, and React would otherwise leave a blank screen.
 */
export class PageErrorBoundary extends Component<PageErrorBoundaryProps, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    if (!this.state.failed) return this.props.children;
    const { locale, active = true, onBack } = this.props;
    const zh = locale === 'zh';
    return (
      <div className="page-error" hidden={!active} role="alert">
        <p>{zh ? '页面加载失败，请刷新。Studio 可能刚更新过。'
          : 'This page failed to load. Reload it; Studio may have just been updated.'}</p>
        <div className="page-error__actions">
          <Button variant="default" onClick={() => window.location.reload()}>{zh ? '刷新页面' : 'Reload page'}</Button>
          {onBack ? (
            <Button onClick={() => { this.setState({ failed: false }); onBack(); }}>
              {zh ? '返回工作台' : 'Back to Workbench'}
            </Button>
          ) : null}
        </div>
      </div>
    );
  }
}
