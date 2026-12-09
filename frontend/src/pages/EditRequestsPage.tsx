import { useCallback, useEffect, useState } from "react";
import { Link, Navigate } from "react-router-dom";
import { useSelector } from "react-redux";
import { PageHeader, Spinner, EmptyState } from "../components/ui";
import { FileTextIcon } from "../components/icons";
import { invoicesAPI } from "../services/api";

type EditRequestFull = {
  id: number;
  invoice_id: number;
  invoice_number: string;
  customer_name?: string | null;
  requested_by: string;
  reason?: string | null;
  status: string;
  created_at: string;
  reviewed_by?: string | null;
  reviewed_at?: string | null;
  used_at?: string | null;
};

const STATUS_LABELS: Record<string, string> = {
  pending: "در انتظار بررسی",
  approved: "تأیید شده",
  rejected: "رد شده",
  used: "ویرایش انجام شده",
};

const STATUS_CLASSES: Record<string, string> = {
  pending: "bg-amber-500/15 text-amber-600 border-amber-500/30",
  approved: "bg-green-500/15 text-green-600 border-green-500/30",
  rejected: "bg-red-500/15 text-red-600 border-red-500/30",
  used: "bg-blue-500/15 text-blue-600 border-blue-500/30",
};

const persianDateTime = (dateStr?: string | null): string => {
  if (!dateStr) return "---";
  try {
    return new Intl.DateTimeFormat("fa-IR", {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(dateStr));
  } catch {
    return dateStr;
  }
};

// Managers-only management page for invoice edit requests: requests
// waiting for a decision, separated from the ones already reviewed
// (approved / rejected / edit used). The backend enforces the same
// manager rule on the API itself.
const EditRequestsPage = () => {
  const currentUser = useSelector((s: any) => s.auth.currentUser);
  const isManager = Boolean(currentUser?.is_staff || currentUser?.is_superuser);
  const [tab, setTab] = useState<"pending" | "reviewed">("pending");
  const [items, setItems] = useState<EditRequestFull[]>([]);
  const [pendingCount, setPendingCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [{ data }, pending] = await Promise.all([
        invoicesAPI.editRequests(tab),
        invoicesAPI.editRequests("pending"),
      ]);
      setItems(data);
      setPendingCount(pending.data.length);
    } catch {
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [tab]);

  useEffect(() => {
    if (!isManager) return undefined;
    refresh();
    window.addEventListener("mohaseb:data-changed", refresh);
    return () => window.removeEventListener("mohaseb:data-changed", refresh);
  }, [isManager, refresh]);

  if (!isManager) return <Navigate to="/" replace />;

  const review = async (item: EditRequestFull, decision: string) => {
    setActionLoading(`${item.id}_${decision}`);
    try {
      await invoicesAPI.reviewEditRequest(item.invoice_id, item.id, decision);
      await refresh();
    } finally {
      setActionLoading(null);
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="درخواست‌های ویرایش فاکتور"
        description="بررسی درخواست‌های ویرایش فاکتورهای پرداخت‌شده — فقط مدیران"
      />

      <div
        className="flex flex-wrap gap-2"
        role="tablist"
        aria-label="وضعیت درخواست‌های ویرایش"
      >
        <button
          type="button"
          role="tab"
          aria-selected={tab === "pending"}
          onClick={() => setTab("pending")}
          className={`px-4 py-2.5 rounded-xl border text-sm font-medium transition-all ${tab === "pending" ? "bg-blue-600 border-blue-500 text-white shadow-lg shadow-blue-500/20" : "bg-slate-800/50 border-slate-700/50 text-slate-300 hover:bg-slate-700/60"}`}
        >
          در انتظار بررسی ({pendingCount.toLocaleString("fa-IR")})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "reviewed"}
          onClick={() => setTab("reviewed")}
          className={`px-4 py-2.5 rounded-xl border text-sm font-medium transition-all ${tab === "reviewed" ? "bg-blue-600 border-blue-500 text-white shadow-lg shadow-blue-500/20" : "bg-slate-800/50 border-slate-700/50 text-slate-300 hover:bg-slate-700/60"}`}
        >
          بررسی‌شده
        </button>
      </div>

      <div className="bg-slate-800/50 border border-slate-700/50 rounded-2xl overflow-hidden">
        {loading ? (
          <Spinner />
        ) : items.length === 0 ? (
          <EmptyState
            icon={<FileTextIcon />}
            title={
              tab === "pending"
                ? "درخواستی در انتظار بررسی نیست"
                : "هنوز درخواستی بررسی نشده است"
            }
            description={
              tab === "pending"
                ? "وقتی کاربری برای ویرایش فاکتور پرداخت‌شده درخواست بدهد، اینجا نمایش داده می‌شود"
                : "درخواست‌های تأیید یا ردشده و ویرایش‌های انجام‌شده اینجا فهرست می‌شوند"
            }
          />
        ) : (
          <div className="divide-y divide-slate-700/30">
            {items.map((item) => (
              <div
                key={item.id}
                className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="space-y-1 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/invoices/${item.invoice_id}`}
                      className="font-semibold text-blue-500 hover:underline whitespace-nowrap"
                    >
                      {item.invoice_number}
                    </Link>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${STATUS_CLASSES[item.status] || STATUS_CLASSES.pending}`}
                    >
                      {STATUS_LABELS[item.status] || item.status}
                    </span>
                  </div>
                  <p className="text-slate-400 text-xs">
                    {item.customer_name || "بدون نام مشتری"}
                    <span className="mx-2">·</span>
                    درخواست‌کننده: {item.requested_by}
                    <span className="mx-2">·</span>
                    {persianDateTime(item.created_at)}
                  </p>
                  {item.reason && (
                    <p className="text-slate-400 text-xs">
                      دلیل: {item.reason}
                    </p>
                  )}
                  {tab === "reviewed" && item.reviewed_by && (
                    <p className="text-slate-500 text-xs">
                      بررسی‌کننده: {item.reviewed_by}
                      {item.reviewed_at && (
                        <>
                          <span className="mx-2">·</span>
                          {persianDateTime(item.reviewed_at)}
                        </>
                      )}
                      {item.used_at && (
                        <>
                          <span className="mx-2">·</span>
                          زمان ویرایش: {persianDateTime(item.used_at)}
                        </>
                      )}
                    </p>
                  )}
                </div>
                {tab === "pending" && (
                  <div className="flex gap-2 shrink-0">
                    <button
                      onClick={() => review(item, "approve")}
                      disabled={!!actionLoading}
                      className="rounded-lg bg-green-600 px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
                    >
                      تأیید یک‌بار ویرایش
                    </button>
                    <button
                      onClick={() => review(item, "reject")}
                      disabled={!!actionLoading}
                      className="rounded-lg border border-red-300 px-3 py-2 text-xs text-red-600 disabled:opacity-50"
                    >
                      رد درخواست
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export default EditRequestsPage;
