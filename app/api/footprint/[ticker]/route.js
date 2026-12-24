import { requireProxyAuthHeaders } from '@/lib/serverAuth';

const BACKEND_URL = process.env.BACKEND_URL || process.env.NEXT_PUBLIC_BACKEND_URL || 'http://localhost:8000';

export async function GET(request, { params }) {
    const { headers, errorResponse } = requireProxyAuthHeaders(request);
    if (errorResponse) return errorResponse;

    const { ticker } = await params;
    const url = new URL(request.url);
    const forceLive = url.searchParams.get('force_live');
    const qs = forceLive ? `?force_live=${encodeURIComponent(forceLive)}` : '';
    const backendUrl = `${BACKEND_URL}/footprint/${encodeURIComponent(ticker)}${qs}`;

    try {
        const res = await fetch(backendUrl, {
            method: 'GET',
            headers,
            cache: 'no-store',
        });
        const data = await res.json();
        return Response.json(data, { status: res.status });
    } catch (err) {
        return Response.json({ detail: err.message || 'Failed to connect to backend' }, { status: 502 });
    }
}
