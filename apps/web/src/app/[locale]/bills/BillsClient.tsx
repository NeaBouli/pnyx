"use client";

import { useState, useEffect, useMemo, useRef } from "react";
import { useLocale } from "next-intl";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { ekklesia, municipal, Bill, BillQueryParams } from "@/lib/api";
import { BILLS_PAGE_SIZE, type InitialBills } from "@/lib/initial-data";
import ParliamentFreshness from "@/components/ParliamentFreshness";
import { hasParliamentProvenance } from "@/lib/parliament-source";
import ParliamentAttribution from "@/components/ParliamentAttribution";
import StatusBadge from "@/components/StatusBadge";
import RelevanceButtons from "@/components/RelevanceButtons";

type Periferia = { id: number; name_el: string; name_en: string | null };
type Dimos = { id: number; name_el: string; name_en: string | null };

const STATUS_FILTERS = [
  { key: "",                label_el: "Όλα",             label_en: "All" },
  { key: "ACTIVE",          label_el: "Ανοιχτά",         label_en: "Open" },
  { key: "WINDOW_24H",      label_el: "24ω",             label_en: "24h" },
  { key: "PARLIAMENT_VOTED",label_el: "Βουλή Αποφάσισε", label_en: "Voted" },
  { key: "OPEN_END",        label_el: "Αρχείο",          label_en: "Archive" },
];

const LEVEL_FILTERS = [
  { key: "",          label_el: "Όλα",        label_en: "All" },
  { key: "NATIONAL",  label_el: "Επικράτεια / Βουλή", label_en: "Nationwide / Parliament" },
  { key: "REGIONAL",  label_el: "Περιφέρεια", label_en: "Region" },
  { key: "MUNICIPAL", label_el: "Δήμος",      label_en: "Municipality" },
  { key: "DIAVGEIA",       label_el: "Διαύγεια",   label_en: "Diavgeia" },
  { key: "INSTITUTIONAL", label_el: "Φορείς",     label_en: "Institutions" },
];

const PAGE_SIZE = BILLS_PAGE_SIZE;

function defaultBillParams(status: string): BillQueryParams {
  return { limit: PAGE_SIZE + 1, offset: 0, include_institutional: true, ...(status ? { status } : {}) };
}

export default function BillsClient({ initial }: { initial: InitialBills | null }) {
  const locale = useLocale();
  const searchParams = useSearchParams();
  const urlStatus = searchParams.get("status") || "";
  // Server prefetch is only usable when it answered the exact query of this first render.
  const [seedParams, setSeedParams] = useState<BillQueryParams | null>(() =>
    initial && initial.status === urlStatus ? defaultBillParams(urlStatus) : null);
  const [bills, setBills] = useState<Bill[]>(() => (seedParams && initial ? initial.bills : []));
  const [statusFilter, setStatusFilter] = useState(urlStatus);
  const [levelFilter, setLevelFilter] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [resolvedParams, setResolvedParams] = useState<BillQueryParams | null>(seedParams);
  const [error, setError] = useState<string | null>(null);
  const [periferiaList, setPeriferiaList] = useState<Periferia[]>([]);
  const [dimosList, setDimosList] = useState<Dimos[]>([]);
  const [selectedPeriferia, setSelectedPeriferia] = useState<number | null>(null);
  const [selectedDimos, setSelectedDimos] = useState<number | null>(null);
  const requestSequence = useRef(0);
  const dimosRequestSequence = useRef(0);

  // Sync URL ?status= param on navigation (render-time adjustment)
  const [prevUrlStatus, setPrevUrlStatus] = useState(urlStatus);
  if (prevUrlStatus !== urlStatus) {
    setPrevUrlStatus(urlStatus);
    if (urlStatus !== statusFilter) {
      setStatusFilter(urlStatus);
      setPage(1);
    }
  }

  useEffect(() => {
    municipal.periferias().then(setPeriferiaList).catch(() => setPeriferiaList([]));
  }, []);

  useEffect(() => {
    const requestId = ++dimosRequestSequence.current;
    if (selectedPeriferia === null) {
      return;
    }

    let cancelled = false;
    municipal.dimoi(selectedPeriferia)
      .then((rows) => {
        if (!cancelled && requestId === dimosRequestSequence.current) setDimosList(rows);
      })
      .catch(() => {
        if (!cancelled && requestId === dimosRequestSequence.current) setDimosList([]);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedPeriferia]);

  const billQueryParams: BillQueryParams = useMemo(() => {
    const params: BillQueryParams = {
      limit: PAGE_SIZE + 1,
      offset: (page - 1) * PAGE_SIZE,
      include_institutional: true,
    };

    if (statusFilter) {
      params.status = statusFilter;
    }

    if (search.trim()) {
      params.q = search.trim();
    }

    if (levelFilter === "NATIONAL") {
      params.governance = "NATIONAL";
    } else if (levelFilter === "REGIONAL") {
      params.governance = "REGIONAL";
      if (selectedPeriferia) params.periferia_id = selectedPeriferia;
    } else if (levelFilter === "MUNICIPAL") {
      params.governance = "MUNICIPAL";
      if (selectedDimos) {
        params.dimos_id = selectedDimos;
        if (selectedPeriferia) {
          params.periferia_id = selectedPeriferia;
        }
      }
    }

    if (levelFilter === "DIAVGEIA") {
      params.source = "DIAVGEIA";
    }

    if (levelFilter === "INSTITUTIONAL") {
      params.governance = "INSTITUTIONAL";
    }

    // Keep the seed's identity while the query is unchanged, so it counts as resolved.
    if (seedParams && JSON.stringify(params) === JSON.stringify(seedParams)) {
      return seedParams;
    }
    return params;
  }, [statusFilter, levelFilter, selectedPeriferia, selectedDimos, search, page, seedParams]);

  // First query change retires the seed for good; returning to the default refetches.
  if (seedParams && billQueryParams !== seedParams) {
    setSeedParams(null);
  }

  useEffect(() => {
    if (billQueryParams === seedParams) return;
    const requestId = ++requestSequence.current;
    let cancelled = false;
    ekklesia.getBills(billQueryParams)
      .then(r => {
        if (cancelled || requestId !== requestSequence.current) return;
        setBills(r.data);
        setError(null);
        setResolvedParams(billQueryParams);
      })
      .catch(() => {
        if (cancelled || requestId !== requestSequence.current) return;
        setBills([]);
        setError(locale === "el" ? "Σφάλμα σύνδεσης API" : "API connection error");
        setResolvedParams(billQueryParams);
      });
    return () => {
      cancelled = true;
    };
  }, [billQueryParams, seedParams, locale]);

  // Loading solange die Ergebnisse nicht zur aktuellen Abfrage gehören
  const loading = resolvedParams !== billQueryParams;

  const hasNextPage = bills.length > PAGE_SIZE;
  const paginated = bills.slice(0, PAGE_SIZE);

  const titleKey = locale === "el" ? "title_el" : "title_en";
  const pillKey  = locale === "el" ? "pill_el"  : "pill_en";
  const shortKey = locale === "el" ? "summary_short_el" : "summary_short_en";
  const isEl = locale === "el";

  return (
    <main className="min-h-screen bg-gray-50">
      <div className="max-w-3xl mx-auto px-6 py-10">
        {/* Header */}
        <div className="mb-2">
          <h1 className="text-3xl font-black text-gray-900">
            {isEl ? "Νομοσχέδια" : "Parliament Bills"}
          </h1>
        </div>
        <p className="text-gray-500 mb-6">
          {isEl
            ? "Ψηφίστε για πραγματικά κοινοβουλευτικά νομοσχέδια"
            : "Vote on real parliamentary bills"}
        </p>

        {/* Search */}
        <div className="mb-4">
          <input
            type="text"
            value={search}
            onChange={e => { setSearch(e.target.value); setPage(1); }}
            placeholder={isEl ? "Αναζήτηση νομοσχεδίου..." : "Search bills..."}
            className="w-full px-4 py-3 bg-white border border-gray-200 rounded-xl text-sm text-gray-900 placeholder-gray-400 focus:outline-none focus:border-blue-400 focus:ring-1 focus:ring-blue-400 transition-colors"
          />
        </div>

        {/* Governance Level Filter */}
        <div className="flex gap-2 mb-4 flex-wrap">
          {LEVEL_FILTERS.map(f => (
            <button
              key={f.key}
              onClick={() => {
                setLevelFilter(f.key);
                setPage(1);
                if (f.key !== "REGIONAL" && f.key !== "MUNICIPAL") {
                  setSelectedPeriferia(null);
                  setDimosList([]);
                }
                if (f.key !== "MUNICIPAL") {
                  setSelectedDimos(null);
                }
              }}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                levelFilter === f.key
                  ? "bg-blue-100 text-blue-700 border border-blue-300"
                  : "bg-white text-gray-500 border border-gray-200 hover:border-gray-300 hover:text-gray-700"
              }`}
            >
              {isEl ? f.label_el : f.label_en}
            </button>
          ))}
        </div>

        {(levelFilter === "REGIONAL" || levelFilter === "MUNICIPAL") && (
          <div className="mb-4 grid gap-3 sm:grid-cols-2">
            <label className="text-sm font-semibold text-gray-700">
              {isEl ? "Περιφέρεια" : "Region"}
              <select value={selectedPeriferia ?? ""}
                onChange={(event) => {
                  const value = event.target.value ? Number(event.target.value) : null;
                  setSelectedPeriferia(value);
                  setSelectedDimos(null);
                  if (value === null) setDimosList([]);
                  setPage(1);
                }}
                className="mt-1 w-full rounded-lg border border-gray-200 bg-white px-3 py-2.5 text-sm font-normal text-gray-800">
                <option value="">{isEl ? "Όλες οι περιφέρειες" : "All regions"}</option>
                {periferiaList.map((region) => (
                  <option key={region.id} value={region.id}>{!isEl && region.name_en ? region.name_en : region.name_el}</option>
                ))}
              </select>
            </label>
            {levelFilter === "MUNICIPAL" && (
              <label className="text-sm font-semibold text-gray-700">
                {isEl ? "Δήμος" : "Municipality"}
                <select value={selectedDimos ?? ""} disabled={selectedPeriferia === null}
                  onChange={(event) => { setSelectedDimos(event.target.value ? Number(event.target.value) : null); setPage(1); }}
                  className="mt-1 w-full rounded-lg border border-gray-200 bg-white px-3 py-2.5 text-sm font-normal text-gray-800 disabled:bg-gray-100 disabled:text-gray-400">
                  <option value="">{selectedPeriferia === null ? (isEl ? "Επιλέξτε πρώτα περιφέρεια" : "Select a region first") : (isEl ? "Όλοι οι δήμοι (πανελλαδικά)" : "All municipalities (nationwide)")}</option>
                  {dimosList.map((dimos) => (
                    <option key={dimos.id} value={dimos.id}>{!isEl && dimos.name_en ? dimos.name_en : dimos.name_el}</option>
                  ))}
                </select>
              </label>
            )}
          </div>
        )}

        {/* Status Filter Tabs */}
        <div className="flex gap-2 mb-8 flex-wrap">
          {STATUS_FILTERS.map(f => (
            <button
              key={f.key}
              onClick={() => { setStatusFilter(f.key); setPage(1); }}
              className={`px-4 py-2 rounded-xl text-sm font-semibold transition-colors ${
                statusFilter === f.key
                  ? "bg-blue-600 text-white shadow-sm"
                  : "bg-white text-gray-500 hover:text-gray-900 border border-gray-200 hover:border-gray-300"
              }`}
            >
              {isEl ? f.label_el : f.label_en}
            </button>
          ))}
        </div>

        {/* Error */}
        {error && (
          <div className="bg-red-50 border border-red-200 rounded-xl p-4 mb-6 text-red-700 text-sm">
            {error}
          </div>
        )}

        {/* Loading */}
        {loading && (
          <div className="space-y-4">
            {[1,2,3].map(i => (
              <div key={i} className="bg-white rounded-2xl p-6 border border-gray-200 animate-pulse">
                <div className="h-4 bg-gray-200 rounded w-3/4 mb-3" />
                <div className="h-3 bg-gray-100 rounded w-1/2" />
              </div>
            ))}
          </div>
        )}

        {/* Empty State */}
        {!loading && bills.length === 0 && !error && (
          <div className="text-center py-16 text-gray-400">
            <div className="w-16 h-16 bg-blue-100 rounded-2xl flex items-center justify-center text-3xl mx-auto mb-4">
              🏛️
            </div>
            <p className="text-gray-600 font-medium">
              {isEl ? "Δεν βρέθηκαν νομοσχέδια" : "No bills found"}
            </p>
            {search && (
              <button onClick={() => { setSearch(""); setPage(1); }} className="mt-2 text-blue-600 text-sm hover:underline">
                {isEl ? "Καθαρισμός αναζήτησης" : "Clear search"}
              </button>
            )}
          </div>
        )}

        {/* Bills List */}
        <div className="space-y-4">
          {paginated.map(bill => (
            <article
              key={bill.id}
              className="relative block bg-white rounded-2xl p-6 border border-gray-200 hover:border-blue-400 hover:shadow-md transition-all group"
            >
              <div className="flex flex-col sm:flex-row sm:justify-between items-start gap-4 mb-3">
                <div className="flex flex-wrap max-w-full items-center gap-2">
                  <StatusBadge status={bill.status} locale={locale} />
                  {bill.source === "DIAVGEIA" && (
                    <span className="px-2 py-0.5 bg-sky-100 text-sky-700 text-xs font-bold rounded-md">
                      ΔΙΑΥΓΕΙΑ
                    </span>
                  )}
                </div>
                <span className="text-xs text-gray-400 font-mono min-w-0 max-w-full break-all text-right self-end sm:self-auto">{bill.id}</span>
              </div>

              <h2 className="font-semibold text-lg text-gray-900 mb-2 group-hover:text-blue-700 transition-colors leading-snug">
                <Link href={`bills/${bill.id}`} className="after:absolute after:inset-0 after:rounded-2xl">
                  {bill[titleKey as keyof Bill] as string || bill.title_el}
                </Link>
              </h2>
              <ParliamentAttribution bill={bill} locale={locale} />
              {hasParliamentProvenance(bill) && <ParliamentFreshness bill={bill} locale={locale} />}

              {(bill[shortKey as keyof Bill] || bill[pillKey as keyof Bill]) && (
                <div className={hasParliamentProvenance(bill) ? "border-t border-gray-200 pt-3 mt-3" : undefined}>
                  {hasParliamentProvenance(bill) && <p className="text-xs font-semibold text-gray-600 mb-1">
                    {isEl ? "Σύνοψη — ekklesia" : "Summary — ekklesia"}
                  </p>}
                  <p className="text-gray-500 text-sm leading-relaxed">
                    {(bill[shortKey as keyof Bill] || bill[pillKey as keyof Bill]) as string}
                  </p>
                </div>
              )}

              {bill.categories && (
                <div className="flex gap-2 mt-3 flex-wrap">
                  {bill.categories.map(cat => (
                    <span key={cat}
                      className="px-2 py-1 bg-gray-100 rounded-lg text-xs text-gray-500">
                      {cat}
                    </span>
                  ))}
                </div>
              )}

              {bill.arweave_tx_id && (
                <a
                  href={`https://viewblock.io/arweave/tx/${bill.arweave_tx_id}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={(e) => e.stopPropagation()}
                  className="relative z-10 inline-flex items-center gap-1.5 mt-3 px-3 py-1.5 bg-purple-50 border border-purple-300 rounded-lg text-xs font-bold text-purple-700 hover:bg-purple-100 transition-colors"
                >
                  ⛓ Arweave: {bill.arweave_tx_id.substring(0, 12)}…
                </a>
              )}

              {bill.status === "OPEN_END" && (bill.consensus_count ?? 0) > 0 && (
                <div className="mt-3 flex items-center gap-2 text-sm">
                  <span className="text-purple-600 font-bold">
                    ⚖️ {((bill.consensus_score ?? 0) > 0 ? "+" : "")}{(bill.consensus_score ?? 0).toFixed(1)}
                  </span>
                  <span className="text-gray-400 text-xs">
                    ({bill.consensus_count} {isEl ? "αξιολογήσεις" : "ratings"})
                  </span>
                </div>
              )}

              <div className="flex items-center justify-between mt-4">
                <div className="relative z-10">
                  <RelevanceButtons billId={bill.id} initialScore={bill.relevance_score ?? 0} locale={locale} compact />
                </div>
                <Link href={`bills/${bill.id}`} className="relative z-10 text-blue-600 text-sm font-semibold group-hover:text-blue-700">
                  {isEl ? "Λεπτομέρειες →" : "Details →"}
                </Link>
              </div>
            </article>
          ))}
        </div>

        {/* Pagination */}
        {!loading && (page > 1 || hasNextPage) && (
          <div className="flex items-center justify-between mt-8 bg-white rounded-xl p-4 border border-gray-200">
            <span className="text-sm text-gray-500">
              {isEl
                ? `Σελίδα ${page}`
                : `Page ${page}`}
            </span>
            <div className="flex gap-2">
              <button
                onClick={() => setPage(p => Math.max(1, p - 1))}
                disabled={page <= 1}
                className="w-9 h-9 flex items-center justify-center rounded-lg border border-gray-200 text-gray-600 hover:border-blue-400 hover:text-blue-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors font-bold"
              >
                ◀
              </button>
              <span className="flex items-center px-3 text-sm font-semibold text-gray-700">
                {page}
              </span>
              <button
                onClick={() => setPage(p => p + 1)}
                disabled={!hasNextPage}
                className="w-9 h-9 flex items-center justify-center rounded-lg border border-gray-200 text-gray-600 hover:border-blue-400 hover:text-blue-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors font-bold"
              >
                ▶
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Footer */}
      <footer className="border-t border-gray-200 px-6 py-6 text-center text-xs text-gray-600">
        <p>
          {isEl
            ? "Μη κρατική εφαρμογή — ενημερωτικός χαρακτήρας"
            : "Non-governmental application — informational purposes only"}
        </p>
        <p className="mt-1">
          © 2026 V-Labs IT Solutions & Development — MIT License —{" "}
          <a href="https://github.com/NeaBouli/pnyx" className="hover:text-gray-600" target="_blank">
            Open Source
          </a>
        </p>
      </footer>
    </main>
  );
}
