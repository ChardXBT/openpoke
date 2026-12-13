type JsonBodyError = 'invalid' | 'unreadable';
type JsonBodyResult = { ok: true; body: any } | { ok: false; reason: JsonBodyError };

export async function readOptionalJsonBody(req: Request): Promise<JsonBodyResult> {
  let bytes: ArrayBuffer;
  try {
    bytes = await req.arrayBuffer();
  } catch {
    // A cancelled or failed stream is not a malformed JSON document.
    return { ok: false, reason: 'unreadable' };
  }

  let text: string;
  try {
    // Do not silently substitute replacement characters in submitted identifiers.
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch (error) {
    if (error instanceof TypeError) return { ok: false, reason: 'invalid' };
    throw error;
  }
  if (text.length === 0) return { ok: true, body: {} };
  try {
    return { ok: true, body: JSON.parse(text) };
  } catch (error) {
    if (error instanceof SyntaxError) return { ok: false, reason: 'invalid' };
    throw error;
  }
}

export function jsonBodyErrorResponse(reason: JsonBodyError): Response {
  const error = reason === 'unreadable' ? 'Unable to read request body' : 'Invalid JSON body';
  return new Response(JSON.stringify({ ok: false, error }), {
    status: 400,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}
