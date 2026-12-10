import { AppLink } from "../navigation";
import { ProductLogo } from "./ProductLogo";

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <AppLink
      aria-label="ReqPilotX 首页"
      className={`brand-lockup${compact ? " is-compact" : ""}`}
      to="/"
    >
      <ProductLogo variant="lockup" className="brand-logo-lockup" />
      <ProductLogo variant="symbol" className="brand-logo-symbol" />
    </AppLink>
  );
}
