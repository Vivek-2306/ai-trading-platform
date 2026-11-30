import Link from "next/link";
import { Card } from "@/components/ui/card";

export function AccessNotice({ reason }: { reason: "forbidden" | "unavailable" }) {
  return (
    <Card>
      <h1 className="font-medium">
        {reason === "forbidden" ? "You do not have access to this page" : "Cannot check sign-in"}
      </h1>
      <p className="mt-2 text-sm text-muted">
        {reason === "forbidden" ? (
          <>
            Your role does not include it. Ask a super admin if you need it.{" "}
            <Link href="/" className="text-accent underline">
              Go to the overview
            </Link>
          </>
        ) : (
          <>
            The API did not answer, so nothing is shown.{" "}
            <Link href="/status" className="text-accent underline">
              Check the system status
            </Link>
          </>
        )}
      </p>
    </Card>
  );
}
