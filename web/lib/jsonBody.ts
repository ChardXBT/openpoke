type JsonBodyResult = { ok: true; body: any } | { ok: false };

export async function readOptionalJsonBody(req: Request): Promise<JsonBodyResult> {
  const text = await req.text();
  if (text.length === 0) return { ok: true, body: {} };
  try {
    return { ok: true, body: JSON.parse(text) };
  } catch (error) {
    if (error instanceof SyntaxError) return { ok: false };
    throw error;
  }
}

export function invalidJsonBodyResponse(): Response {
  return new Response(JSON.stringify({ ok: false, error: 'Invalid JSON body' }), {
    status: 400,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}
