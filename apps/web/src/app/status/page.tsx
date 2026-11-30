import { AccessNotice } from "@/components/access-notice";
import { AutoRefresh } from "@/components/auto-refresh";
import { DataQualityCard } from "@/components/data-quality";
import { StatusPill } from "@/components/status-pill";
import { Card, CardTitle } from "@/components/ui/card";
import { getDataQuality, getSystemStatus } from "@/lib/api";
import { requireAccess } from "@/lib/session";

export const dynamic = "force-dynamic";

const NAMES: Record<string, string> = { database: "Database", redis: "Redis" };

export default async function Status() {
  const access = await requireAccess("market:read");
  // With the API down nobody can be checked; the health checks themselves are public, and
  // this is the page that says what is wrong.
  if (!access.ok && access.reason === "forbidden") return <AccessNotice reason="forbidden" />;
  const [status, quality] = await Promise.all([
    getSystemStatus(),
    access.ok ? getDataQuality() : null,
  ]);
  const services: { name: string; ok: boolean; note: string }[] =
    status.api === "down"
      ? [{ name: "API", ok: false, note: "Not reachable" }]
      : [
          { name: "API", ok: true, note: `v${status.version} · ${status.environment}` },
          ...Object.entries(status.checks).map(([key, value]) => ({
            name: NAMES[key] ?? key,
            ok: value === "ok",
            note: value === "ok" ? "Connected" : "Unavailable",
          })),
        ];

  return (
    <div className="space-y-6">
      <AutoRefresh />
      <div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">System status</h1>
        <p className="mt-1 text-muted">Updates every 10 seconds.</p>
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        {services.map((service) => (
          <Card key={service.name}>
            <CardTitle>{service.name}</CardTitle>
            <div className="mt-3">
              <StatusPill ok={service.ok} label={service.ok ? "Operational" : "Down"} />
            </div>
            <p className="mt-3 text-sm text-muted">{service.note}</p>
          </Card>
        ))}
      </div>
      <DataQualityCard quality={quality} />
    </div>
  );
}
