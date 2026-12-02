import type { DeliveryStatus, TicketPriority, TicketStatus } from "@/lib/api";

const DATE_TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : DATE_TIME.format(date);
}

const STATUS_STYLE: Record<TicketStatus, string> = {
  OPEN: "bg-blue-50 text-blue-800 ring-blue-200",
  ASSIGNED: "bg-indigo-50 text-indigo-800 ring-indigo-200",
  IN_PROGRESS: "bg-amber-50 text-amber-800 ring-amber-200",
  RESOLVED: "bg-green-50 text-green-800 ring-green-200",
  CLOSED: "bg-gray-100 text-gray-700 ring-gray-200",
};

const PRIORITY_STYLE: Record<TicketPriority, string> = {
  low: "bg-gray-100 text-gray-700 ring-gray-200",
  normal: "bg-sky-50 text-sky-800 ring-sky-200",
  high: "bg-orange-50 text-orange-800 ring-orange-200",
  urgent: "bg-red-50 text-red-800 ring-red-200",
};

const DELIVERY_STYLE: Record<DeliveryStatus, string> = {
  PENDING: "bg-gray-100 text-gray-700 ring-gray-200",
  SENT: "bg-green-50 text-green-800 ring-green-200",
  FAILED: "bg-red-50 text-red-800 ring-red-200",
};

function Badge({ className, children }: { className: string; children: string }) {
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${className}`}>{children}</span>;
}

export const statusLabel = (status: TicketStatus) => status.replace("_", " ").toLowerCase();

export function StatusBadge({ status }: { status: TicketStatus }) {
  return <Badge className={STATUS_STYLE[status]}>{statusLabel(status)}</Badge>;
}

export function PriorityBadge({ priority }: { priority: TicketPriority }) {
  return <Badge className={PRIORITY_STYLE[priority]}>{priority}</Badge>;
}

export function DeliveryBadge({ status }: { status: DeliveryStatus }) {
  return <Badge className={DELIVERY_STYLE[status]}>{status.toLowerCase()}</Badge>;
}
