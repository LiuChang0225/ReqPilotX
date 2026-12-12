import { useUiLocale } from "../../shared/i18n/locale";

const zh = (source: string, _english: string) => source;
const en = (_source: string, english: string) => english;

/** Use the release workbench's locale. Only translate controls, never customer evidence. */
export function useProgramLanguage() {
  const language = useUiLocale() === "en-US" ? "en" : "zh";
  return { language, t: language === "en" ? en : zh } as const;
}
