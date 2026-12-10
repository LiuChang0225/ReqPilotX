import { useUiCopy } from "../i18n/locale";
import { AppLink } from "../navigation";
import { ProductLogo } from "./ProductLogo";

export function Brand({ compact = false }: { compact?: boolean }) {
  const ui = useUiCopy();
  return (
    <AppLink
      aria-label={ui("ReqPilotX 首页")}
      className={`brand-lockup${compact ? " is-compact" : ""}`}
      to="/"
    >
      <ProductLogo variant="lockup" className="brand-logo-lockup" />
      <ProductLogo variant="symbol" className="brand-logo-symbol" />
    </AppLink>
  );
}
