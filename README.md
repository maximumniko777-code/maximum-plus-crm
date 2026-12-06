# MAXIMUM+ CRM

Backend and mobile-friendly web panel for MAXIMUM+.

## Render environment variables
- SUPABASE_URL
- SUPABASE_ANON_KEY
- SUPABASE_SERVICE_ROLE_KEY

Never expose SUPABASE_SERVICE_ROLE_KEY in the browser or commit it to Git.

## Local run
```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 10000
```

The first owner profile must be provisioned securely after the first Supabase Auth user is created. RLS is enabled on all CRM tables; browser clients do not receive direct table access. API routes authenticate the Supabase user and check the role before using the server-side database client.
