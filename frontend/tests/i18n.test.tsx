import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LocaleProvider, useT } from "../src/i18n";
import {
  Button,
  Field,
  PageHeading,
  SectionTabs,
  Table,
} from "../src/components/ui";

function Harness() {
  const { locale, setLocale, tx } = useT();
  return (
    <div>
      <select
        aria-label="Language"
        value={locale}
        onChange={(e) => setLocale(e.target.value as "en" | "ur" | "ur-Latn")}
      >
        <option value="en">EN</option>
        <option value="ur">اردو</option>
        <option value="ur-Latn">Roman Urdu</option>
      </select>
      <nav>
        <span>{tx("Overview")}</span>
        <span>{tx("Sales")}</span>
        <span>{tx("Purchases")}</span>
      </nav>
      <PageHeading
        eyebrow="WORKSPACE SETTINGS"
        title="Workspace settings"
        description="Manage your accounting context, team access and privacy requests."
      />
      <SectionTabs
        id="settings"
        label="Settings sections"
        value="suppliers"
        onChange={() => {}}
        items={[
          ["business", "Business"],
          ["suppliers", "Suppliers"],
          ["reminders", "Reminders"],
        ]}
      />
      <Field label="Refund amount">
        <input name="amount" />
      </Field>
      <Button>Send on WhatsApp</Button>
      <Table
        caption="Payment history"
        rows={[]}
        rowKey={() => "0"}
        columns={[
          { label: "Date", render: () => "" },
          { label: "Amount", render: () => "" },
        ]}
      />
    </div>
  );
}

describe("Workspace i18n (EN / Urdu / Roman Urdu)", () => {
  it("translates visible UI copy and sets RTL for Urdu and LTR for Roman Urdu", async () => {
    const user = userEvent.setup();
    render(
      <LocaleProvider initialLocale="en">
        <Harness />
      </LocaleProvider>,
    );

    expect(document.documentElement.dir).toBe("ltr");
    expect(screen.getByRole("heading", { name: "Workspace settings" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Suppliers" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send on WhatsApp" })).toBeInTheDocument();

    // Switch to Urdu (اردو): flips RTL AND translates actual UI text
    await user.selectOptions(screen.getByLabelText("Language"), "ur");
    expect(document.documentElement.dir).toBe("rtl");
    expect(
      await screen.findByRole("heading", { name: "ورک اسپیس کی ترتیبات" }),
    ).toBeInTheDocument();
    expect(screen.getByText("جائزہ")).toBeInTheDocument();
    expect(screen.getByText("فروخت")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "سپلائرز" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "یاددہانیاں" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "واٹس ایپ پر بھیجیں" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("ریفنڈ کی رقم")).toBeInTheDocument();
    expect(screen.getByText("تاریخ")).toBeInTheDocument();

    // Switch to Roman Urdu: restores LTR AND translates UI into Roman Urdu
    await user.selectOptions(screen.getByLabelText("Language"), "ur-Latn");
    expect(document.documentElement.dir).toBe("ltr");
    expect(
      await screen.findByRole("heading", { name: "Workspace ki Tarteebat" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Jaiza")).toBeInTheDocument();
    expect(screen.getByText("Farokht")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Yaddahaniyan" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "WhatsApp par Bhejein" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Refund ki Raqam")).toBeInTheDocument();
    expect(screen.getByText("Tareekh")).toBeInTheDocument();

    // Switch back to English cleanly
    await user.selectOptions(screen.getByLabelText("Language"), "en");
    expect(document.documentElement.dir).toBe("ltr");
    expect(
      screen.getByRole("heading", { name: "Workspace settings" }),
    ).toBeInTheDocument();
  });
});
