import { createContext, useCallback, useContext, useEffect, useMemo, useState, type PropsWithChildren } from "react";

type UiLocale = "zh-CN" | "en-US";
export type UiCopy = (source: string, values?: readonly unknown[]) => string;

const languageKey = "reqx-language";
type Catalog = Readonly<Partial<Record<string, string>>>;
let englishCatalog: Catalog | undefined;
let catalogRequest: Promise<Catalog> | undefined;

function loadEnglish(): Promise<Catalog> {
  catalogRequest ??= import("./en.json").then(
    ({ default: messages }) => {
      englishCatalog = messages;
      return messages;
    },
    (error: unknown) => {
      catalogRequest = undefined;
      throw error;
    },
  );
  return catalogRequest;
}

export function originalUiCopy(source: string, values?: readonly unknown[]): string {
  return values
    ? source.replace(/\{(\d+)\}/g, (placeholder, index: string) => {
      const offset = Number(index);
      return offset < values.length ? String(values[offset]) : placeholder;
    })
    : source;
}

function translateEnglish(catalog: Catalog, source: string, values?: readonly unknown[]): string {
  const key = source.trim().replace(/\s+/g, " ");
  const message = Object.hasOwn(catalog, key) ? catalog[key] : undefined;
  if (message === undefined) return originalUiCopy(source, values);

  const leading = source.match(/^\s*/)?.[0] ?? "";
  const trailing = source.match(/\s*$/)?.[0] ?? "";
  return leading + originalUiCopy(message, values) + trailing;
}

function readLocale(value: string | null): UiLocale {
  return value === "en-US" || value === "en" ? "en-US" : "zh-CN";
}

function initialLocale(): UiLocale {
  try {
    return readLocale(window.localStorage.getItem(languageKey));
  } catch {
    return "zh-CN";
  }
}

interface LocalePreferences {
  locale: UiLocale;
  setLocale: (locale: UiLocale) => void;
  copy: UiCopy;
  loading: boolean;
  loadFailed: boolean;
}

const LocaleContext = createContext<LocalePreferences>({
  locale: "zh-CN",
  setLocale: (_locale: UiLocale) => {},
  copy: originalUiCopy,
  loading: false,
  loadFailed: false,
});

export function UiLocaleProvider({ children }: PropsWithChildren) {
  const [requestedLocale, updateLocale] = useState(initialLocale);
  const [catalog, setCatalog] = useState(() => englishCatalog);
  const [loadFailed, setLoadFailed] = useState(false);
  const loading = requestedLocale === "en-US" && !catalog && !loadFailed;
  const locale = requestedLocale === "en-US" && catalog ? "en-US" : "zh-CN";

  useEffect(() => {
    if (!loading) return;
    let active = true;
    void loadEnglish().then(
      (messages) => { if (active) setCatalog(messages); },
      () => { if (active) setLoadFailed(true); },
    );
    return () => { active = false; };
  }, [loading]);

  const setLocale = useCallback((next: UiLocale) => {
    setLoadFailed(false);
    updateLocale(next);
    try {
      window.localStorage.setItem(languageKey, next);
    } catch {
      // The current page can still switch when storage is unavailable.
    }
  }, []);

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  useEffect(() => {
    function syncLocale(event: StorageEvent) {
      if (event.key !== languageKey && event.key !== null) return;
      setLoadFailed(false);
      updateLocale(readLocale(event.newValue));
    }
    window.addEventListener("storage", syncLocale);
    return () => window.removeEventListener("storage", syncLocale);
  }, []);

  const value = useMemo<LocalePreferences>(
    () => ({
      locale,
      setLocale,
      loading,
      loadFailed,
      copy: locale === "en-US" && catalog
        ? (source: string, values?: readonly unknown[]) => translateEnglish(catalog, source, values)
        : originalUiCopy,
    }),
    [catalog, loadFailed, loading, locale, setLocale],
  );
  return <LocaleContext.Provider value={value}>{children}</LocaleContext.Provider>;
}

export function useUiCopy(): UiCopy {
  return useContext(LocaleContext).copy;
}

export function useUiLocale(): UiLocale {
  return useContext(LocaleContext).locale;
}

export function LanguageSwitch() {
  const { locale, setLocale, loading, loadFailed } = useContext(LocaleContext);
  const englishActive = locale === "en-US";
  const next = englishActive ? "zh-CN" : "en-US";
  const label = englishActive ? "Switch to Chinese" : "切换为英文";
  return (
    <button
      type="button"
      className="button ghost compact language-switch"
      aria-label={label}
      title={loadFailed ? "英文加载失败，点击重试" : label}
      disabled={loading}
      aria-busy={loading}
      onClick={() => setLocale(next)}
    >
      <span lang={next}>{englishActive ? "中文" : "EN"}</span>
    </button>
  );
}
