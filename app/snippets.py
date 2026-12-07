"""Built-in starter templates for the editor's "Insert" menu.

These seed the template store (see snippet_store.py) until the user changes it.
"""

SNIPPETS = [
    {
        "id": "frontend-http",
        "label": "Frontend (HTTP)",
        "text": """
frontend fe_http
    bind :80
    mode http
    option forwardfor
    default_backend be_app
""",
    },
    {
        "id": "frontend-https",
        "label": "Frontend (HTTPS + redirect)",
        "text": """
frontend fe_https
    bind :80
    bind :443 ssl crt /etc/haproxy/certs/
    mode http
    http-request redirect scheme https code 301 unless { ssl_fc }
    http-response set-header Strict-Transport-Security "max-age=31536000"
    default_backend be_app
""",
    },
    {
        "id": "backend",
        "label": "Backend (round-robin)",
        "text": """
backend be_app
    mode http
    balance roundrobin
    option httpchk GET /healthz
    http-check expect status 200
    server app1 10.0.0.11:8080 check
    server app2 10.0.0.12:8080 check
""",
    },
    {
        "id": "listen-tcp",
        "label": "Listen (TCP passthrough)",
        "text": """
listen ls_tcp
    bind :5432
    mode tcp
    option tcp-check
    server db1 10.0.0.21:5432 check
""",
    },
    {
        "id": "host-routing",
        "label": "Host-based routing (ACL)",
        "text": """
    acl host_example hdr(host) -i www.example.com
    use_backend be_example if host_example
""",
    },
    {
        "id": "server",
        "label": "Server line",
        "text": """
    server name 10.0.0.10:8080 check inter 2s fall 3 rise 2
""",
    },
    {
        "id": "stats",
        "label": "Stats page",
        "text": """
frontend stats
    bind :8404
    mode http
    stats enable
    stats uri /stats
    stats refresh 10s
""",
    },
]
