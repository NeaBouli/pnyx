import type React from "react";
import { describe, expect, it, vi } from "vitest";
import ParliamentAttribution, { type AttributionBill } from "./ParliamentAttribution";

const native = vi.hoisted(() => ({ openURL: vi.fn() }));
vi.mock("react-native", () => ({
  View: "View", Text: "Text", TouchableOpacity: "TouchableOpacity",
  StyleSheet: { create: (styles: unknown) => styles }, Linking: { openURL: native.openURL },
}));

type Node = React.ReactElement<{ children?: React.ReactNode; accessibilityRole?: string; onPress?: (event: unknown) => void }>;
function nodes(value: React.ReactNode): Node[] {
  if (Array.isArray(value)) return value.flatMap(nodes);
  if (!value || typeof value !== "object" || !("props" in value)) return [];
  const node = value as Node;
  return [node, ...nodes(node.props.children)];
}
function text(value: React.ReactNode): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(text).join("");
  return value && typeof value === "object" && "props" in value ? text((value as Node).props.children) : "";
}

const bill: AttributionBill = {
  source: "PARLIAMENT", source_last_success: "2026-07-16T21:30:00Z", created_at: "2026-01-01T23:30:00",
  official_source_url: "https://www.hellenicparliament.gr/bill/123",
  parliament_url: "https://www.hellenicparliament.gr/bill/fallback",
};

const NEGATIVE = ["http://www.hellenicparliament.gr/bill/123", "https://evil.example/", "https://www.hellenicparliament.gr@evil.example/", "https://evil.example@www.hellenicparliament.gr/", "https://user:pass@www.hellenicparliament.gr/", "https://www.hellenicparliament.gr:443/", "https://www.hellenicparliament.gr:444/", "https://www.hellenicparliament.gr.evil.example/", "https://www.hellenicparliament.gr./", "//www.hellenicparliament.gr/", "javascript:alert(1)", "not a url", "https://www.hellenicparliament.gr\\@evil.example/", "https://www.hellenicparliament.gr\n.evil.example/"];

describe.each(["el", "en"])("native Parliament attribution in %s", (locale) => {
  it("prefers the official submitted_date over created_at and the global source timestamp, as an official date (no fallback suffix)", () => {
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date: "2026-03-05" }, locale });
    expect(text(tree)).toContain(locale === "el"
      ? "Αναδημοσίευση από τη διαδικτυακή πύλη της Βουλής των Ελλήνων"
      : "Republished from the website of the Hellenic Parliament");
    expect(text(tree)).toContain((locale === "el" ? "Ημερομηνία: " : "Date: ") + "05/03/2026");
    expect(text(tree)).not.toContain("προσθήκης");
    expect(text(tree)).not.toContain("added");
    const link = nodes(tree).find(node => node.props.accessibilityRole === "link")!;
    expect(text(link)).toBe(locale === "el" ? "Πρωτότυπο" : "Original");
    const stopPropagation = vi.fn();
    link.props.onPress!({ stopPropagation });
    expect(stopPropagation).toHaveBeenCalledOnce();
    expect(native.openURL).toHaveBeenLastCalledWith(bill.official_source_url);
  });

  it("never uses the global source-poll timestamp as the bill's own date, even when it differs from created_at and no submitted_date is supplied", () => {
    // Regression for the confirmed defect: two bills weeks apart in real age
    // both showed the same global source_last_success. created_at (this
    // bill's own column) must win regardless of what source_last_success is.
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date: null, source_last_success: "2099-12-31T00:00:00Z" }, locale });
    expect(text(tree)).toContain((locale === "el" ? "Ημερομηνία: " : "Date: ") + "02/01/2026");
    expect(text(tree)).not.toContain("2099");
  });

  it("does not invent a bill date from source freshness when both bill dates are missing", () => {
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date: null, created_at: null }, locale });
    expect(text(tree)).toContain(locale === "el" ? "Μη διαθέσιμη" : "Unavailable");
    expect(text(tree)).not.toContain("16/07/2026");
  });

  it("interprets a naive submitted timestamp as UTC before Athens formatting", () => {
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date: "2026-03-05T23:30:00" }, locale });
    expect(text(tree)).toContain("06/03/2026");
    expect(text(tree)).not.toContain("date added");
  });

  it.each([null, "", "invalid"])("falls back to created_at, truthfully labelled as the import date (not official), when submitted_date is %s", (submitted_date) => {
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date, official_source_url: null }, locale });
    expect(text(tree)).toContain("02/01/2026");
    expect(text(tree)).toContain(locale === "el" ? "(ημερομηνία προσθήκης)" : "(date added)");
    nodes(tree).find(node => node.props.accessibilityRole === "link")!.props.onPress!({ stopPropagation: vi.fn() });
    expect(native.openURL).toHaveBeenLastCalledWith(bill.parliament_url);
  });

  it.each(["", "invalid"])("treats an unparseable submitted_date (%s) as not supplied, not as a valid official date", (submitted_date) => {
    const tree = ParliamentAttribution({ bill: { ...bill, submitted_date }, locale });
    expect(text(tree)).toContain((locale === "el" ? "Ημερομηνία: " : "Date: ") + "02/01/2026"
      + (locale === "el" ? " (ημερομηνία προσθήκης)" : " (date added)"));
  });

  it.each(["DIAVGEIA", "UNKNOWN", null, undefined, ""])("does not attribute source %s to Parliament", (source) => {
    expect(ParliamentAttribution({ bill: { ...bill, source }, locale })).toBeNull();
  });

  it("does not invent a date for an official original without timestamps", () => {
    const tree = ParliamentAttribution({ bill: { ...bill, source_last_success: null, created_at: null }, locale });
    expect(text(tree)).toContain(locale === "el" ? "Ημερομηνία: Μη διαθέσιμη" : "Date: Unavailable");
    expect(nodes(tree).some(node => node.props.accessibilityRole === "link")).toBe(true);
  });

  it("rejects executable source links", () => {
    const tree = ParliamentAttribution({ bill: { ...bill, official_source_url: "javascript:alert(1)", parliament_url: null }, locale });
    expect(tree).toBeNull();
  });

  it("does not attribute a legacy admin proposal merely because source defaulted to PARLIAMENT", () => {
    expect(ParliamentAttribution({ bill: { source: "PARLIAMENT" }, locale })).toBeNull();
  });
  it.each(["https://hellenicparliament.gr/bill", "https://www.hellenicparliament.gr/bill"])("attributes a Parliament import with official URL %s", url => {
    const tree = ParliamentAttribution({ bill: { source: "PARLIAMENT", parliament_url: url }, locale });
    expect(text(tree)).toContain(locale === "el" ? "Αναδημοσίευση" : "Republished");
    nodes(tree).find(node => node.props.accessibilityRole === "link")!.props.onPress!({ stopPropagation: vi.fn() });
    expect(native.openURL).toHaveBeenLastCalledWith(url);
  });
  it.each(NEGATIVE)("omits attribution and links when the only URL is unsafe: %s", url => {
    for (const field of ["official_source_url", "parliament_url"]) {
      expect(ParliamentAttribution({ bill: { ...bill, official_source_url: null, parliament_url: null, [field]: url }, locale })).toBeNull();
    }
  });
  it.each(NEGATIVE)("falls back to a validated Parliament URL when the preferred URL is unsafe: %s", official_source_url => {
    const tree = ParliamentAttribution({ bill: { ...bill, official_source_url }, locale });
    nodes(tree).find(node => node.props.accessibilityRole === "link")!.props.onPress!({ stopPropagation: vi.fn() });
    expect(native.openURL).toHaveBeenLastCalledWith(bill.parliament_url);
    expect(text(tree)).toContain(locale === "el" ? "Αναδημοσίευση" : "Republished");
  });
});
