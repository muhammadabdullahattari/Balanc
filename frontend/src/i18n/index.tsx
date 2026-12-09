import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { en, type TranslationKey } from "./en";
import { ur } from "./ur";
import { urLatn } from "./ur-Latn";
import { translatePhrase } from "./phrases";

export type AppLocale = "en" | "ur" | "ur-Latn";

const DICTIONARIES: Record<AppLocale, Record<TranslationKey, string>> = {
  en,
  ur,
  "ur-Latn": urLatn,
};

type LocaleContextValue = {
  locale: AppLocale;
  dir: "ltr" | "rtl";
  setLocale: (next: AppLocale) => void;
  t: (key: TranslationKey) => string;
  tx: (text: string) => string;
  txNode: (node: ReactNode) => ReactNode;
};

const LocaleContext = createContext<LocaleContextValue>({
  locale: "en",
  dir: "ltr",
  setLocale: () => {},
  t: (key) => en[key],
  tx: (text) => text,
  txNode: (node) => node,
});

export function LocaleProvider({
  initialLocale,
  children,
}: {
  initialLocale?: string | null;
  children: ReactNode;
}) {
  const [locale, setLocaleState] = useState<AppLocale>(() => {
    if (
      initialLocale === "en" ||
      initialLocale === "ur" ||
      initialLocale === "ur-Latn"
    ) {
      return initialLocale;
    }
    try {
      const saved = localStorage.getItem("ledgerpilot-locale");
      if (saved === "en" || saved === "ur" || saved === "ur-Latn") return saved;
    } catch {
      /* Storage optional */
    }
    return "en";
  });

  useEffect(() => {
    if (
      initialLocale === "en" ||
      initialLocale === "ur" ||
      initialLocale === "ur-Latn"
    ) {
      setLocaleState(initialLocale);
    }
  }, [initialLocale]);

  const dir: "ltr" | "rtl" = locale === "ur" ? "rtl" : "ltr";

  useEffect(() => {
    if (typeof document !== "undefined") {
      document.documentElement.dir = dir;
      document.documentElement.lang = locale;
    }
    try {
      localStorage.setItem("ledgerpilot-locale", locale);
    } catch {
      /* Storage optional */
    }
  }, [dir, locale]);

  const setLocale = useCallback((next: AppLocale) => {
    setLocaleState(next);
  }, []);

  const t = useCallback(
    (key: TranslationKey) => DICTIONARIES[locale][key] ?? en[key],
    [locale],
  );

  const tx = useCallback(
    (text: string) => translatePhrase(locale, text),
    [locale],
  );

  const txNode = useCallback(
    (node: ReactNode): ReactNode => {
      if (locale === "en" || node == null || typeof node === "boolean") {
        return node;
      }
      if (typeof node === "string") {
        return translatePhrase(locale, node);
      }
      if (Array.isArray(node)) {
        return node.map((item) =>
          typeof item === "string" ? translatePhrase(locale, item) : item,
        );
      }
      return node;
    },
    [locale],
  );

  return (
    <LocaleContext.Provider value={{ locale, dir, setLocale, t, tx, txNode }}>
      {children}
    </LocaleContext.Provider>
  );
}

export function useT() {
  return useContext(LocaleContext);
}
