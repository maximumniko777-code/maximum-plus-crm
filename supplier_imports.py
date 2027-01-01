import csv
import io
import json
import logging
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from openpyxl import load_workbook


logger = logging.getLogger(__name__)


def _optional_row(query):
    """Return one row safely when a Supabase maybe-single query has no result."""
    response = query.limit(1).execute()
    if response is None:
        return None
    data = getattr(response, "data", None)
    if isinstance(data, list):
        return data[0] if data else None
    return data


def cleanup_partial_import(db, bucket, images_bucket, import_id, price_path, uploaded_paths):
    """Best-effort compensation; log failures so orphaned objects can be investigated."""
    cleanup_failures = []
    try:
        db.table("crm_supplier_imports").delete().eq("id", import_id).execute()
    except Exception:
        cleanup_failures.append("database_batch")
        logger.exception("Supplier import rollback could not delete batch %s", import_id)
    try:
        db.storage.from_(bucket).remove([price_path])
    except Exception:
        cleanup_failures.append("price_file")
        logger.exception("Supplier import rollback could not delete price file for batch %s", import_id)
    if uploaded_paths:
        try:
            db.storage.from_(images_bucket).remove(uploaded_paths)
        except Exception:
            cleanup_failures.append("product_images")
            logger.exception("Supplier import rollback could not delete product images for batch %s", import_id)
    return cleanup_failures



def build_supplier_imports_router(db, auth_client):
    router = APIRouter()
    bucket = "crm-supplier-imports"
    images_bucket = "crm-product-images"
    roles = {"owner", "manager"}

    def current_user(authorization: Optional[str] = Header(default=None)):
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "Потрібен вхід у CRM")
        try:
            auth_user = auth_client.auth.get_user(authorization.split(" ", 1)[1].strip()).user
        except Exception as exc:
            raise HTTPException(401, "Сесія недійсна або завершилась") from exc
        if not auth_user:
            raise HTTPException(401, "Користувача не знайдено")
        profile = _optional_row(db.table("crm_profiles").select("user_id,full_name,role,is_active").eq(
            "user_id", auth_user.id
        ).eq("is_active", True))
        if not profile or profile.get("role") not in roles:
            raise HTTPException(403, "Імпорт постачальників доступний лише власнику або менеджеру")
        return profile

    def norm(value):
        return re.sub(r"[^a-zа-яіїє0-9]+", "", str(value or "").strip().lower())

    aliases = {
        "sku": {"sku", "артикул", "кодтовару", "код", "vendorcode", "article"},
        "name": {"name", "назва", "товар", "найменування", "product", "productname"},
        "category": {"category", "категорія", "група", "розділ"},
        "barcode": {"barcode", "штрихкод", "ean"},
        "purchase_price": {"purchaseprice", "закупівельнаціна", "ціназакупки", "цінапостачальника", "ціна"},
        "description": {"description", "опис", "характеристики"},
        "unit": {"unit", "одиниця", "одвиміру"},
        "image": {"image", "photo", "фото", "зображення", "imageurl", "посиланнянафото"},
    }

    def parse_rows(filename, content):
        ext = PurePosixPath(filename or "").suffix.lower()
        if ext == ".csv":
            text = None
            for enc in ("utf-8-sig", "cp1251", "utf-8"):
                try:
                    text = content.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                raise HTTPException(400, "Не вдалося прочитати CSV. Збережіть файл у UTF-8 або Windows-1251.")
            sample = text[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=";,\\t")
            except csv.Error:
                dialect = csv.excel
            raw = list(csv.reader(io.StringIO(text), dialect))
        elif ext in {".xlsx", ".xlsm"}:
            try:
                wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
                ws = wb.active
                raw = list(ws.iter_rows(values_only=True))
                wb.close()
            except Exception as exc:
                raise HTTPException(400, "Не вдалося прочитати Excel-файл. Перезбережіть його у форматі .xlsx.") from exc
        else:
            raise HTTPException(415, "Підтримуються прайс-листи CSV та XLSX")
        if len(raw) < 2:
            raise HTTPException(400, "У файлі немає рядків товарів")
        headers = [norm(x) for x in raw[0]]
        mapping = {}
        for field, names in aliases.items():
            for idx, header in enumerate(headers):
                if header in names:
                    mapping[field] = idx
                    break
        if "name" not in mapping:
            raise HTTPException(400, "Не знайдено обов'язкову колонку «Назва товару»")
        if "purchase_price" not in mapping:
            raise HTTPException(400, "Не знайдено колонку «Закупівельна ціна» або «Ціна»")
        rows = []
        for line_no, row in enumerate(raw[1:], start=2):
            if not row or not any(str(x or "").strip() for x in row):
                continue
            def get(field, default=""):
                idx = mapping.get(field)
                return row[idx] if idx is not None and idx < len(row) else default
            name = str(get("name") or "").strip()
            if not name:
                continue
            try:
                price_raw = str(get("purchase_price", "0") or "0").replace(" ", "").replace(",", ".")
                price = float(re.sub(r"[^0-9.\\-]", "", price_raw))
                if price < 0:
                    raise ValueError()
            except Exception:
                raise HTTPException(400, f"Некоректна закупівельна ціна у рядку {line_no}")
            rows.append({
                "line_no": line_no,
                "sku": str(get("sku") or "").strip() or None,
                "name": name[:500],
                "category": str(get("category") or "").strip() or None,
                "barcode": str(get("barcode") or "").strip() or None,
                "purchase_price": round(price, 2),
                "description": str(get("description") or "").strip() or None,
                "unit": str(get("unit") or "шт.").strip()[:40] or "шт.",
                "image_filename": str(get("image") or "").strip() or None,
            })
        if not rows:
            raise HTTPException(400, "Не знайдено жодного товарного рядка")
        if len(rows) > 5000:
            raise HTTPException(413, "В одному імпорті дозволено не більше 5000 товарів")
        return rows

    @router.get("/api/supplier-imports")
    def list_imports(user=Depends(current_user)):
        return db.table("crm_supplier_imports").select(
            "id,supplier_name,source_filename,markup_percent,status,total_rows,created_at,confirmed_at"
        ).order("created_at", desc=True).limit(200).execute().data or []

    @router.post("/api/supplier-imports/upload")
    async def upload_import(
        file: UploadFile = File(...),
        images_zip: Optional[UploadFile] = File(default=None),
        supplier_name: str = Form(..., min_length=2, max_length=250),
        markup_percent: float = Form(default=25, ge=0, le=500),
        user=Depends(current_user),
    ):
        content = await file.read(12 * 1024 * 1024 + 1)
        if not content or len(content) > 12 * 1024 * 1024:
            raise HTTPException(413, "Прайс порожній або перевищує 12 МБ")
        rows = parse_rows(file.filename or "", content)
        import_id = str(uuid.uuid4())
        image_map = {}
        uploaded_paths = []
        price_path = f"{import_id}/price{PurePosixPath(file.filename or 'price.xlsx').suffix.lower()}"
        try:
            db.storage.from_(bucket).upload(
                price_path,
                content,
                file_options={"content-type": file.content_type or "application/octet-stream", "upsert": "false"}
            )
            if images_zip and images_zip.filename:
                zdata = await images_zip.read(40 * 1024 * 1024 + 1)
                if len(zdata) > 40 * 1024 * 1024:
                    raise HTTPException(413, "ZIP з фотографіями перевищує 40 МБ")
                try:
                    archive = zipfile.ZipFile(io.BytesIO(zdata))
                except Exception as exc:
                    raise HTTPException(400, "Архів фотографій пошкоджений або не є ZIP") from exc
                # Bound archive metadata and decompressed payload to mitigate ZIP bombs.
                infos = archive.infolist()
                if len(infos) > 10000:
                    raise HTTPException(413, "В архіві забагато елементів (ліміт 10000)")
                declared_uncompressed = 0
                image_count = 0
                uploaded_uncompressed = 0
                allowed_image_exts = {".jpg", ".jpeg", ".png", ".webp"}
                image_mimes = {
                    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".png": "image/png", ".webp": "image/webp",
                }
                for info in infos:
                    if info.is_dir():
                        continue
                    if info.flag_bits & 0x1:
                        raise HTTPException(400, "Зашифровані ZIP-архіви не підтримуються")
                    if info.file_size < 0 or info.compress_size < 0:
                        raise HTTPException(400, "Некоректні метадані ZIP-архіву")
                    declared_uncompressed += info.file_size
                    if declared_uncompressed > 150 * 1024 * 1024:
                        raise HTTPException(413, "Розпакований архів перевищує безпечний ліміт 150 МБ")
                    if info.file_size and (
                        info.compress_size == 0
                        or info.file_size > max(info.compress_size, 1) * 200
                    ):
                        raise HTTPException(413, "Виявлено підозрілий коефіцієнт стиснення ZIP-архіву")
                    normalized_name = (info.filename or "").replace("\\", "/")
                    path = PurePosixPath(normalized_name)
                    if path.is_absolute() or ".." in path.parts:
                        continue
                    ext = path.suffix.lower()
                    if ext not in allowed_image_exts:
                        continue
                    image_count += 1
                    if image_count > 500:
                        raise HTTPException(413, "В архіві забагато фотографій (ліміт 500)")
                    if info.file_size > 8 * 1024 * 1024:
                        raise HTTPException(413, "Одна фотографія перевищує ліміт 8 МБ")
                    uploaded_uncompressed += info.file_size
                    if uploaded_uncompressed > 100 * 1024 * 1024:
                        raise HTTPException(413, "Загальний обсяг фотографій перевищує ліміт 100 МБ")
                    blob = archive.read(info)
                    if len(blob) != info.file_size:
                        raise HTTPException(400, "Розмір розпакованого файлу не відповідає ZIP-метаданим")
                    valid_signature = (
                        (ext in {".jpg", ".jpeg"} and blob.startswith(b"\xff\xd8\xff"))
                        or (ext == ".png" and blob.startswith(b"\x89PNG\r\n\x1a\n"))
                        or (ext == ".webp" and len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP")
                    )
                    if not valid_signature:
                        raise HTTPException(415, "Вміст фотографії не відповідає її розширенню")
                    mime = image_mimes[ext]
                    object_path = f"{import_id}/images/{uuid.uuid4().hex}{ext}"
                    # Track before upload so rollback also attempts to remove a partially-created object.
                    uploaded_paths.append(object_path)
                    db.storage.from_(images_bucket).upload(object_path, blob, file_options={"content-type": mime, "upsert":"false"})
                    public_url = db.storage.from_(images_bucket).get_public_url(object_path)
                    image_map[norm(path.stem)] = public_url
                archive.close()
            db.table("crm_supplier_imports").insert({
                "id": import_id, "supplier_name": supplier_name.strip(),
                "source_filename": (file.filename or "price")[:255],
                "markup_percent": markup_percent, "status": "review",
                "total_rows": len(rows), "created_by": user["user_id"],
            }).execute()
            for row in rows:
                image_name = row.pop("image_filename") or row.get("sku") or ""
                image_key = norm(PurePosixPath(str(image_name).replace("\\\\", "/")).stem)
                row["image_path"] = image_map.get(image_key)
                row["import_id"] = import_id
                row["status"] = "pending"
                db.table("crm_supplier_import_items").insert(row).execute()
            return {"id": import_id, "supplier_name": supplier_name, "total_rows": len(rows),
                    "matched_images": sum(1 for r in db.table("crm_supplier_import_items").select("id").eq("import_id", import_id).not_.is_("image_path", "null").execute().data or [])}
        except HTTPException:
            cleanup_partial_import(db, bucket, images_bucket, import_id, price_path, uploaded_paths)
            raise
        except Exception as exc:
            cleanup_partial_import(db, bucket, images_bucket, import_id, price_path, uploaded_paths)
            raise HTTPException(500, "Не вдалося зберегти імпорт. Перевірте формат файлу та повторіть спробу.") from exc

    @router.get("/api/supplier-imports/{import_id}")
    def import_detail(import_id: str, user=Depends(current_user)):
        if user.get("role") not in roles:
            raise HTTPException(403, "Перегляд імпортів постачальників доступний лише власнику або менеджеру")
        batch = _optional_row(db.table("crm_supplier_imports").select("*").eq("id", import_id))
        if not batch:
            raise HTTPException(404, "Імпорт не знайдено")
        items = db.table("crm_supplier_import_items").select("*").eq("import_id", import_id).order("line_no").limit(5000).execute().data or []
        products = db.table("crm_products").select("id,name,sku,barcode").limit(5000).execute().data or []
        for item in items:
            if item.get("sku"):
                match = next((p for p in products if p.get("sku") and p["sku"].lower() == item["sku"].lower()), None)
                item["matched_product_id"] = match["id"] if match else None
                item["matched_product_name"] = match["name"] if match else None
            else:
                item["matched_product_id"] = None
                item["matched_product_name"] = None
            if item.get("image_path"):
                try:
                    signed = item["image_url"] = item["image_path"] if str(item["image_path"]).startswith("https://") else None
                except Exception:
                    item["image_url"] = None
        batch["items"] = items
        return batch

    @router.post("/api/supplier-imports/{import_id}/confirm")
    def confirm_import(import_id: str, user=Depends(current_user)):
        if user.get("role") not in {"owner", "manager"}:
            raise HTTPException(403, "Підтверджувати імпорт може лише власник або менеджер")
        try:
            result = db.rpc("crm_confirm_supplier_import", {
                "p_import_id": import_id,
                "p_confirmed_by": user["user_id"],
            }).execute()
            return result.data
        except Exception as exc:
            message = str(exc)
            if any(term in message for term in ("не знайдено", "вже опрацьовано", "немає товарів", "лише активний")):
                raise HTTPException(409, message) from exc
            raise HTTPException(400, "Не вдалося підтвердити імпорт. Перевірте артикули та дані прайсу.") from exc

    @router.post("/api/supplier-imports/{import_id}/reject")
    def reject_import(import_id: str, user=Depends(current_user)):
        if user.get("role") not in roles:
            raise HTTPException(403, "Відхиляти імпорти постачальників може лише власник або менеджер")
        batch = _optional_row(db.table("crm_supplier_imports").select("id,status").eq("id", import_id))
        if not batch:
            raise HTTPException(404, "Імпорт не знайдено")
        if batch["status"] != "review":
            raise HTTPException(409, "Цей імпорт уже опрацьовано")
        db.table("crm_supplier_imports").update({"status":"rejected"}).eq("id", import_id).execute()
        return {"ok":True,"status":"rejected"}

    return router
