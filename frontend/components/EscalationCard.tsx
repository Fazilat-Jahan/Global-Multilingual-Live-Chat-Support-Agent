"use client";

interface EscalationCardProps {
  ticketNumber: string;
  email?: string | null;
}

/** Spec 20.3: shown once a support ticket exists for this conversation. */
export default function EscalationCard({ ticketNumber, email }: EscalationCardProps) {
  return (
    <div
      role="status"
      className="mt-1 max-w-[85%] rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
    >
      <div className="font-semibold">
        Ticket <span dir="ltr">{ticketNumber}</span>
      </div>
      <div>
        {email ? (
          <>
            We&apos;ll email you at <span dir="ltr" className="font-medium break-all">{email}</span>.
          </>
        ) : (
          "Our support team will contact you by email."
        )}
      </div>
    </div>
  );
}
