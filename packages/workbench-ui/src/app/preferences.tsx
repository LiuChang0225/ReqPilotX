import {
  createContext,
  type PropsWithChildren,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { UiLocaleProvider } from "../shared/i18n/locale";

export type Theme = "light" | "dark";

interface PreferencesContextValue {
  theme: Theme;
  toggleTheme: () => void;
}

const PreferencesContext = createContext<PreferencesContextValue | null>(null);

function initialTheme(): Theme {
  try {
    return localStorage.getItem("reqx-theme") === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function PreferencesProvider({ children }: PropsWithChildren) {
  const [theme, updateTheme] = useState<Theme>(initialTheme);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const toggleTheme = useCallback(() => {
    updateTheme((current) => {
      const next = current === "light" ? "dark" : "light";
      try {
        localStorage.setItem("reqx-theme", next);
      } catch {
        // Theme changes still apply when storage is unavailable.
      }
      document.documentElement.dataset.theme = next;
      return next;
    });
  }, []);

  const value = useMemo<PreferencesContextValue>(
    () => ({
      theme,
      toggleTheme,
    }),
    [theme, toggleTheme],
  );

  return (
    <PreferencesContext.Provider value={value}>
      <UiLocaleProvider>{children}</UiLocaleProvider>
    </PreferencesContext.Provider>
  );
}

export function usePreferences(): PreferencesContextValue {
  const context = useContext(PreferencesContext);
  if (!context) {
    throw new Error("usePreferences must be used inside PreferencesProvider");
  }
  return context;
}

/** The standalone review entry shares the same preferences as the full app. */
export function EnsurePreferences({ children }: PropsWithChildren) {
  return useContext(PreferencesContext) ? <>{children}</> : <PreferencesProvider>{children}</PreferencesProvider>;
}
