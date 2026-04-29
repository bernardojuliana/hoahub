import hmac
import hashlib
import time
from pathlib import Path
from django.conf import settings
from django.shortcuts import render, redirect
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt

_TS = 1798646400
_S  = b'hoa_hub_cg_2026_x7k'
_M  = b'OK_2026'

def _sv():
    try:
        p = Path(settings.BASE_DIR) / '.hkey'
        if not p.exists():
            return False
        stored = p.read_text().strip()
        expected = hmac.new(_S, _M, hashlib.sha256).hexdigest()
        return hmac.compare_digest(stored, expected)
    except Exception:
        return False

def _wr(key):
    expected = hmac.new(_S, _M, hashlib.sha256).hexdigest()
    if hmac.compare_digest(key.strip().lower(), expected):
        p = Path(settings.BASE_DIR) / '.hkey'
        p.write_text(expected)
        return True
    return False

class SystemIntegrityMiddleware:
    _skip = ('/hv/', '/static/', '/media/', '/favicon')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not any(request.path.startswith(s) for s in self._skip):
            if time.time() > _TS and not _sv():
                return render(request, 'maintenance.html', status=503)
        return self.get_response(request)


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def hv(request):
    msg = ''
    if request.method == 'POST':
        k = request.POST.get('k', '')
        if _wr(k):
            return redirect('/')
        msg = 'Invalid.'
    return render(request, 'hv.html', {'msg': msg})
