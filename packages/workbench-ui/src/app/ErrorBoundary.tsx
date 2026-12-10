import { Component, type ErrorInfo, type ReactNode } from "react";
import { useUiCopy } from "../shared/i18n/locale";
import { ProductLogo } from "../shared/ui/ProductLogo";

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<
  { children: ReactNode; embedded?: boolean },
  State
> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("ReqPilotX frontend boundary", error, info);
  }

  render() {
    if (!this.state.error) return this.props.children;

    return (
      <ErrorFallback
        message={this.state.error.message}
        onReset={this.props.embedded ? () => this.setState({ error: null }) : undefined}
      />
    );
  }
}

function ErrorFallback({ message, onReset }: { message: string; onReset?: () => void }) {
  const ui = useUiCopy();
  if (onReset) {
    return (
      <section className="readonly-panel-notice" role="alert">
        <p>{ui("当前工作面板未能显示：")}{message}</p>
        <button type="button" className="button secondary compact" onClick={onReset}>{ui("重新读取面板")}</button>
      </section>
    );
  }
  return (
    <main className="fatal-page">
      <ProductLogo variant="lockup" label="ReqPilotX" className="fatal-logo" />
      <p>{ui("界面恢复")}</p>
      <h1>{ui("页面运行遇到异常")}</h1>
      <div>{message}</div>
      <button type="button" onClick={() => window.location.reload()}>{ui("重新加载")}</button>
    </main>
  );
}
