import { jsonBodyErrorResponse, readOptionalJsonBody } from '@/lib/jsonBody';
import { pythonAuthHeaders } from '@/lib/ownerAuth';

export const runtime = 'nodejs';

export async function POST(req: Request) {
  const parsedBody = await readOptionalJsonBody(req);
  if (!parsedBody.ok) return jsonBodyErrorResponse(parsedBody.reason);
  const body = parsedBody.body;

  const userId = body?.userId || '';
  const connectionId = body?.connectionId || '';
  const connectionRequestId = body?.connectionRequestId || '';

  const serverBase = process.env.PY_SERVER_URL || 'http://localhost:8001';
  const url = `${serverBase.replace(/\/$/, '')}/api/v1/gmail/disconnect`;
  const payload: any = {};
  if (userId) payload.user_id = userId;
  if (connectionId) payload.connection_id = connectionId;
  if (connectionRequestId) payload.connection_request_id = connectionRequestId;

  try {
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json', ...pythonAuthHeaders() },
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => ({}));
    return new Response(JSON.stringify(data), {
      status: resp.status,
      headers: { 'Content-Type': 'application/json; charset=utf-8' },
    });
  } catch (e: any) {
    return new Response(
      JSON.stringify({ ok: false, error: 'Upstream error', detail: e?.message || String(e) }),
      { status: 502, headers: { 'Content-Type': 'application/json; charset=utf-8' } }
    );
  }
}
