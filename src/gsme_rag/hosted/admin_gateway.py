"""Independent deployment of the original operator UI against the existing core.

No disk, database or provider credentials. Supabase company admin sessions protect
the hosted console; backend operator credentials never reach the browser.
"""

from contextlib import asynccontextmanager
import base64
import binascii
import hmac
import html
from pathlib import Path
import os
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse, HTMLResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .gateway import REQUEST_HEADERS, RESPONSE_HEADERS


def create_admin_gateway_app(hostport=None, origin=None, backend_origin=None, secret=None,
                             operator_token=None, *, transport=None):
    hostport = hostport or os.getenv("GSME_ADMIN_BACKEND_HOSTPORT", "")
    origin = (origin or os.getenv("GSME_ADMIN_ORIGIN", "")).rstrip("/")
    backend_origin = (backend_origin or os.getenv("GSME_HOSTED_ORIGIN", "")).rstrip("/")
    secret = secret or os.getenv("GSME_ADMIN_GATEWAY_SECRET", "")
    operator_token = operator_token or os.getenv("GSME_REVIEW_AUTH_TOKEN", "")
    auth_mode = os.getenv("GSME_ADMIN_AUTH_MODE", "basic").strip().lower()
    backend = urlsplit("http://" + hostport)
    public = urlsplit(origin)
    core = urlsplit(backend_origin)
    if (not backend.hostname or not backend.port or backend.username or backend.path or backend.query
            or backend.fragment or backend.netloc != hostport
            or ("." in backend.hostname and backend.hostname != "127.0.0.1")):
        raise ValueError("Configure the existing core's private host:port")
    if auth_mode not in {"basic", "supabase"}:
        raise ValueError("GSME_ADMIN_AUTH_MODE must be basic or supabase")
    if any(p.scheme != "https" or not p.hostname or p.path or p.username or p.query or p.fragment
           for p in (public, core)) or min(len(secret),len(operator_token)) < 32:
        raise ValueError("Admin deployment needs HTTPS origins and matching gateway/operator secrets")

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(120,connect=5),
                                     follow_redirects=False,trust_env=False) as client:
            app.state.client = client
            yield

    app = FastAPI(title="GSME Admin",docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=[public.hostname])
    operator_web=Path(__file__).parents[1]/"storage"/"web"
    hosted_web=Path(__file__).with_name("web")
    def page_headers(embedded=False):
        return {"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer",
                "Strict-Transport-Security":"max-age=31536000",
                "Content-Security-Policy":"default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; "
                    "connect-src 'self' https://accounts.google.com; frame-src 'self' blob: https://accounts.google.com; "
                    "style-src 'self' https://accounts.google.com/gsi/style; img-src 'self' data: blob:; "
                    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors "+("'self'" if embedded else "'none'")}

    async def company_account(request):
        headers = {"x-gsme-admin-origin": origin, "x-gsme-admin-gateway": secret}
        if request.headers.get("cookie"):
            headers["cookie"] = request.headers["cookie"]
        try:
            response = await request.app.state.client.get("http://"+hostport+"/api/access/me", headers=headers)
            if response.status_code == 401:
                return None
            if response.status_code != 200:
                return {"_backend_unavailable": True}
            account = response.json()
            return account if isinstance(account, dict) else None
        except (httpx.RequestError, ValueError):
            return {"_backend_unavailable": True}

    def backend_unavailable(account):
        return isinstance(account, dict) and account.get("_backend_unavailable") is True

    def backend_unavailable_response():
        return JSONResponse({"detail":"Admin sign-in service is temporarily unavailable. Please try again shortly."},
                            status_code=503, headers={"Cache-Control":"no-store"})

    def access_denied():
        # The admin hostname owns its auth cookie. Send regular members to the
        # public app, where they can sign in on the correct site and use chat.
        return RedirectResponse(backend_origin + "/?account=member&signin=1", status_code=303,
                               headers={"Cache-Control": "no-store"})


    @app.api_route("/{path:path}",methods=["GET","HEAD","POST","PUT","PATCH","DELETE"])
    async def proxy(path: str, request: Request):
        if path == "health/live":
            return {"status":"alive","component":"admin_gateway"}
        if request.method not in {"GET","HEAD"} and request.headers.get("origin") != origin:
            return JSONResponse({"detail":"Cross-origin request denied"},status_code=403)
        if any(p in {".",".."} for p in path.split("/")) or "\\" in path:
            return JSONResponse({"detail":"Not found"},status_code=404)
        if auth_mode == "basic":
            valid = False
            try:
                scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
                username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
                valid = (scheme.lower() == "basic" and hmac.compare_digest(username.encode(), b"operator")
                         and hmac.compare_digest(password.encode(), operator_token.encode()))
            except (ValueError, UnicodeError, binascii.Error):
                pass
            if not valid:
                return JSONResponse({"detail":"Sign in required"},status_code=401,
                    headers={"WWW-Authenticate":'Basic realm="GSME admin", charset="UTF-8"',"Cache-Control":"no-store"})
        # Package the original UI here so admin UI releases are independent.
        # Processing and all durable data stay behind the existing core APIs.
        if auth_mode == "supabase" and path in {"", "admin", "operator/admin", "company"} and request.query_params.get("signin")!="1":
            account = await company_account(request)
            if backend_unavailable(account):
                return backend_unavailable_response()
            if not account:
                return RedirectResponse("/?signin=1", status_code=303)
            if account.get("role") != "admin":
                return access_denied()
            if path in {"", "admin"} and request.query_params.get("auth_recovery") != "1":
                return RedirectResponse("/operator/admin", status_code=303)
        if path in {"", "admin"} and request.query_params.get("auth_recovery") == "1":
            # A recovery callback on the admin hostname owns an admin-domain
            # session cookie. Serve the shared password-setup UI here rather
            # than redirecting to the operator dashboard and dropping the
            # recovery success fragment.
            content=(hosted_web/"index.html").read_text(encoding="utf-8")
            main_origin = html.escape(backend_origin, quote=True)
            content=content.replace("</head>",
                f'<meta name="gsme-admin-signin" content="1" data-main-origin="{main_origin}"></head>')
            content=content.replace('<details id="signup-options">', '<details id="signup-options" hidden>')
            main_app_url = html.escape(backend_origin + "/?account=member&signin=1", quote=True)
            content=content.replace('id="main-app-link" class="auth-main-link" href="/"',
                                    f'id="main-app-link" class="auth-main-link" href="{main_app_url}"')
            return HTMLResponse(content,headers=page_headers())
        if path in {"", "admin"} and request.query_params.get("signin")=="1":
            content=(hosted_web/"index.html").read_text(encoding="utf-8")
            main_origin = html.escape(backend_origin, quote=True)
            main_app_url = html.escape(backend_origin + "/?account=member&signin=1", quote=True)
            content=content.replace("</head>",
                f'<meta name="gsme-admin-signin" content="1" data-main-origin="{main_origin}"></head>')
            content=content.replace('<details id="signup-options">', '<details id="signup-options" hidden>')
            content=content.replace('id="main-app-link" class="auth-main-link" href="/"',
                                    f'id="main-app-link" class="auth-main-link" href="{main_app_url}"')
            return HTMLResponse(content,headers=page_headers())
        if path in {"", "admin", "operator/admin"}:
            content=(operator_web/"index.html").read_text(encoding="utf-8")
            if auth_mode == "supabase":
                content=content.replace('<body ', '<body data-hosted-admin="true" ')
            content=content.replace('href="/','href="/operator/').replace('src="/','src="/operator/')
            content=content.replace('data-company-operations="http://127.0.0.1:8020/admin"','data-company-operations="/company"')
            content=content.replace("Local operator access only","Staff admin access").replace("Local administration","Administration")
            content=content.replace("Enter your local operator token from .env.","Signed in with your administrator account.")
            content=content.replace('<div><label for="token">Operator token</label><input id="token" type="password" autocomplete="off"></div>',
                                    '<input id="token" type="hidden" value="">')
            content=content.replace('value="local-test"','value="'+html.escape(os.getenv("GSME_HOSTED_TENANT","company"),quote=True)+'"')
            content=content.replace('<option value="cohere">','<option value="cohere" selected>')
            return HTMLResponse(content,headers=page_headers())
        if path=="company":
            return FileResponse(hosted_web/"admin.html",headers=page_headers(embedded=True))
        if path.startswith(("operator/assets/","assets/")):
            folder=operator_web if path.startswith("operator/") else hosted_web
            filename=path.split("/assets/",1)[-1] if "/assets/" in path else path[len("assets/"):]
            target=(folder/filename).resolve()
            if not target.is_relative_to(folder.resolve()) or not target.is_file():
                return JSONResponse({"detail":"Not found"},status_code=404)
            return FileResponse(target,headers=page_headers())
        if path.startswith(("operator/","api/")) or path=="health/ready":
            target_path="/"+path
        else:
            return JSONResponse({"detail":"Not found"},status_code=404)
        if auth_mode == "supabase" and (path.startswith("operator/") or path == "health/ready"):
            account = await company_account(request)
            if backend_unavailable(account):
                return backend_unavailable_response()
            if not account:
                if path.startswith("operator/api/"):
                    return JSONResponse({"detail":"Sign in again to use administrator tools."},status_code=401,headers=page_headers())
                return RedirectResponse("/?signin=1", status_code=303)
            if account.get("role") != "admin":
                if path.startswith("operator/api/"):
                    return JSONResponse({"detail":"This account does not have Admin access. Switch accounts to continue."},status_code=403,headers=page_headers())
                return access_denied()
        headers={k:v for k,v in request.headers.items() if k.lower() in REQUEST_HEADERS or k.lower()=="x-gsme-token"}
        if not target_path.startswith("/operator/"):
            headers.pop("authorization",None)  # Basic operator auth is never a company identity.
        else:
            headers["authorization"]="Basic "+base64.b64encode(("operator:"+operator_token).encode()).decode("ascii")
        if request.headers.get("origin"):
            headers["origin"]=backend_origin
        headers.update({"x-gsme-admin-origin":origin,"x-gsme-admin-gateway":secret})
        target="http://"+hostport+target_path
        if request.url.query:target+="?"+request.url.query
        try:
            upstream=await request.app.state.client.send(request.app.state.client.build_request(
                request.method,target,headers=headers,content=request.stream() if request.method not in {"GET","HEAD"} else None),stream=True)
        except httpx.RequestError:
            return JSONResponse({"detail":"The application backend is unavailable"},status_code=503)
        response_headers={k:v for k,v in upstream.headers.items() if k.lower() in RESPONSE_HEADERS}
        response_headers.update({"Cache-Control":"no-store","Referrer-Policy":"no-referrer",
                                 "Strict-Transport-Security":"max-age=31536000"})
        location=upstream.headers.get("location","")
        if location.startswith(backend_origin+"/"):
            response_headers["location"]=origin+location[len(backend_origin):]
        response=StreamingResponse(upstream.aiter_raw(),status_code=upstream.status_code,
            headers=response_headers,background=BackgroundTask(upstream.aclose))
        for cookie in upstream.headers.get_list("set-cookie"):
            response.raw_headers.append((b"set-cookie",cookie.encode("latin-1")))
        return response
    return app


def main():
    import uvicorn
    uvicorn.run(create_admin_gateway_app(),host="0.0.0.0",port=int(os.getenv("PORT","10000")),access_log=False)


if __name__ == "__main__":
    main()
