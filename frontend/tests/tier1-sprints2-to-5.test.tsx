import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LocaleProvider, useT } from "../src/i18n";

function LocaleProbe() {
  const { locale, dir, setLocale, t } = useT();
  return (
    <div>
      <span data-testid="locale">{locale}</span>
      <span data-testid="dir">{dir}</span>
      <span data-testid="sales-label">{t("nav.sales")}</span>
      <button type="button" onClick={() => setLocale("ur")}>
        Urdu
      </button>
      <button type="button" onClick={() => setLocale("ur-Latn")}>
        Roman
      </button>
    </div>
  );
}

describe("Sprints 2–5 Frontend i18n & RTL Support", () => {
  it("switches between English LTR, Urdu RTL, and Roman Urdu LTR cleanly", async () => {
    render(
      <LocaleProvider initialLocale="en">
        <LocaleProbe />
      </LocaleProvider>,
    );
    expect(screen.getByTestId("locale").textContent).toBe("en");
    expect(screen.getByTestId("dir").textContent).toBe("ltr");
    expect(screen.getByTestId("sales-label").textContent).toBe("Sales");
    expect(document.documentElement.dir).toBe("ltr");

    fireEvent.click(screen.getByText("Urdu"));
    expect(screen.getByTestId("locale").textContent).toBe("ur");
    expect(screen.getByTestId("dir").textContent).toBe("rtl");
    await waitFor(() => {
      expect(screen.getByTestId("sales-label").textContent).toBe("فروخت");
    });
    expect(document.documentElement.dir).toBe("rtl");

    fireEvent.click(screen.getByText("Roman"));
    expect(screen.getByTestId("locale").textContent).toBe("ur-Latn");
    expect(screen.getByTestId("dir").textContent).toBe("ltr");
    await waitFor(() => {
      expect(screen.getByTestId("sales-label").textContent).toContain(
        "Farokht",
      );
    });
    expect(document.documentElement.dir).toBe("ltr");
  });
});
