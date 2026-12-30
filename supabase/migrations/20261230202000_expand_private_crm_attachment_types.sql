-- Expand private receipt and delivery-note attachments while preserving private access.
-- The 40 MiB per-file cap stays below Supabase Free's documented 50 MB global maximum.
UPDATE storage.buckets
SET
  file_size_limit = 41943040,
  allowed_mime_types = ARRAY[
    'image/jpeg',
    'image/png',
    'image/webp',
    'image/gif',
    'application/pdf',
    'video/mp4',
    'video/webm',
    'video/quicktime',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.ms-excel',
    'text/csv',
    'text/plain'
  ]::text[]
WHERE id IN ('crm-receipts', 'crm-delivery-notes');

-- Do not change bucket visibility: both buckets must remain private.
