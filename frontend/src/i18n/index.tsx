import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { en, type TranslationKey } from "./en";

export type AppLocale = "en" | "ur" | "ur-Latn";

type TranslatorFn = (locale: AppLocale, raw: string) => string;

interface LoadedBundles {
  translatePhrase: TranslatorFn;
  dicts: Partial<Record<AppLocale, Record<TranslationKey, string>>>;
}

let cachedTranslate: TranslatorFn | null = null;
const cachedDicts: Partial<Record<AppLocale, Record<TranslationKey, string>>> = {
  en,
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

  const [bundles, setBundles] = useState<LoadedBundles>(() => ({
    translatePhrase: cachedTranslate ?? ((_l, raw) => raw),
    dicts: { ...cachedDicts },
  }));

  useEffect(() => {
    if (
      initialLocale === "en" ||
      initialLocale === "ur" ||
      initialLocale === "ur-Latn"
    ) {
      setLocaleState(initialLocale);
    }
  }, [initialLocale]);

  // Lazy-load Urdu / Roman Urdu translation bundles only when needed so
  // English visitors never download ~45 KB of unused translations in App.js.
  useEffect(() => {
    if (locale === "en") return;
    if (cachedTranslate && cachedDicts[locale]) {
      setBundles({
        translatePhrase: cachedTranslate,
        dicts: { ...cachedDicts },
      });
      return;
    }
    let active = true;
    void Promise.all([
      cachedTranslate
        ? Promise.resolve({ translatePhrase: cachedTranslate })
        : import("./phrases"),
      cachedDicts[locale]
        ? Promise.resolve(cachedDicts[locale]!)
        : locale === "ur"
          ? import("./ur").then((m) => m.ur)
          : import("./ur-Latn").then((m) => m.urLatn),
    ])
      .then(([phraseMod, dict]) => {
        cachedTranslate = phraseMod.translatePhrase;
        cachedDicts[locale] = dict;
        if (active) {
          setBundles({
            translatePhrase: cachedTranslate,
            dicts: { ...cachedDicts },
          });
        }
      })
      .catch(() => {
        /* Keep English fallback on transient chunk load failure. */
      });
    return () => {
      active = false;
    };
  }, [locale]);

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
    (key: TranslationKey) => bundles.dicts[locale]?.[key] ?? en[key],
    [bundles.dicts, locale],
  );

  const tx = useCallback(
    (text: string) =>
      locale === "en" ? text : bundles.translatePhrase(locale, text),
    [bundles, locale],
  );

  const txNode = useCallback(
    (node: ReactNode): ReactNode => {
      if (locale === "en" || node == null || typeof node === "boolean") {
        return node;
      }
      if (typeof node === "string") {
        return bundles.translatePhrase(locale, node);
      }
      if (Array.isArray(node)) {
        return node.map((item) =>
          typeof item === "string"
            ? bundles.translatePhrase(locale, item)
            : item,
        );
      }
      return node;
    },
    [bundles, locale],
  );

  const value = useMemo(
    () => ({ locale, dir, setLocale, t, tx, txNode }),
    [locale, dir, setLocale, t, tx, txNode],
  );

  return (
    <LocaleContext.Provider value={value}>{children}</LocaleContext.Provider>
  );
}

export function useT() {
  return useContext(LocaleContext);
}
