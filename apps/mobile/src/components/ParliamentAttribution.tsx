import React from "react";
import { Linking, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { hasParliamentProvenance, parliamentOriginalUrl } from "../lib/parliament-source";
import type { Bill } from "../lib/api";
import { colors } from "../theme";

export type AttributionBill = Pick<Bill,
  "source" | "source_last_success" | "created_at" | "submitted_date" | "official_source_url" | "parliament_url">;

// The API's legacy naive timestamps are UTC, irrespective of the reader's timezone.
function parseUtcNaive(value: string | null | undefined): Date | undefined {
  if (!value) return undefined;
  const parsed = new Date(value.includes("T") && !/(Z|[+-]\d{2}:?\d{2})$/i.test(value) ? `${value}Z` : value);
  return Number.isFinite(parsed.getTime()) ? parsed : undefined;
}

export default function ParliamentAttribution({ bill, locale = "el" }: { bill: AttributionBill; locale?: string }) {
  if (!hasParliamentProvenance(bill)) return null;
  const el = locale === "el";
  // Truthful, bill-specific date only: the official submitted_date when the
  // backend supplies one, otherwise this bill's own created_at — clearly
  // labelled as the import date, never silently presented as official.
  // `source_last_success` is a single GLOBAL source-poll timestamp (see
  // services/source_freshness.py) stamped identically onto every bill of a
  // source; it must never be shown here as if it were this bill's own date
  // (that was the confirmed defect — two bills weeks apart in real age both
  // showed the same source-poll instant under "Ημερομηνία:").
  const submitted = parseUtcNaive(bill.submitted_date);
  const added = parseUtcNaive(bill.created_at);
  const date = submitted ?? added;
  const isImportDateFallback = !submitted && !!added;
  const url = parliamentOriginalUrl(bill);
  return (
    <View style={styles.container}>
      <Text style={styles.text}>{el ? "Αναδημοσίευση από τη διαδικτυακή πύλη της Βουλής των Ελλήνων"
        : "Republished from the website of the Hellenic Parliament"}</Text>
      <Text style={styles.text}>
        {el ? "Ημερομηνία: " : "Date: "}
        {date ? date.toLocaleDateString("en-GB", {
          timeZone: "Europe/Athens", day: "2-digit", month: "2-digit", year: "numeric",
        }) : (el ? "Μη διαθέσιμη" : "Unavailable")}
        {date && isImportDateFallback ? (el ? " (ημερομηνία προσθήκης)" : " (date added)") : ""}
      </Text>
      {url && <TouchableOpacity accessibilityRole="link"
        accessibilityHint={el ? "Ανοίγει στο πρόγραμμα περιήγησης" : "Opens in your browser"}
        onPress={(event) => { event.stopPropagation(); void Linking.openURL(url); }} style={styles.linkTarget}>
        <Text style={styles.link}>{el ? "Πρωτότυπο" : "Original"}</Text>
      </TouchableOpacity>}
    </View>
  );
}

const styles = StyleSheet.create({
  container: { marginVertical: 8 },
  text: { color: colors.textSecondary, fontSize: 12, lineHeight: 18 },
  linkTarget: { alignSelf: "flex-start", minHeight: 44, justifyContent: "center" },
  link: { color: colors.primary, fontSize: 12, textDecorationLine: "underline" },
});
