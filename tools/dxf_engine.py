import re
import tempfile

try:
    import ezdxf
    from ezdxf import recover
except ImportError:
    ezdxf = None
    recover = None


def decode_dxf_text(text):
    return str(text)


def encode_dxf_text(text):
    return str(text)


class DXFEngine:
    def __init__(self, tool):
        self.tool = tool

    def _read_doc_with_fallback(self, filepath):
        if ezdxf is None:
            return None

        # Community-proven default for Moroccan cadastre files.
        try:
            return ezdxf.readfile(filepath, encoding="cp1256")
        except Exception:
            pass

        # Force Arabic codepage first to avoid mojibake in memory.
        try:
            return ezdxf.readfile(filepath, encoding="windows-1256")
        except Exception:
            pass

        # 1) FORCE Arabic encoding attempts FIRST to prevent Mojibake
        for enc in ("windows-1256", "cp1256", "utf-8"):
            try:
                # Try standard readfile with explicit encoding
                return ezdxf.readfile(filepath, encoding=enc)
            except Exception:
                pass

            try:
                # Try recover readfile with explicit encoding if standard fails
                doc, _ = recover.readfile(filepath, encoding=enc)
                return doc
            except Exception:
                pass

        # 2) Raw text fallback with tolerant decode
        for enc in ("windows-1256", "cp1256", "utf-8"):
            try:
                with open(filepath, "r", encoding=enc, errors="ignore") as f:
                    content = f.read()
                return ezdxf.readstring(content)
            except Exception:
                pass

        return None

    def _iter_text_entities(self, doc):
        """Yield text-bearing entities from modelspace, INSERT attribs, and block defs."""
        if doc is None:
            return

        # Modelspace scan
        try:
            for entity in doc.modelspace():
                yield entity
                if entity.dxftype() == "INSERT":
                    try:
                        for attrib in entity.attribs:
                            yield attrib
                    except Exception:
                        pass
        except Exception:
            pass

        # Block definitions/layouts scan
        try:
            for block in doc.blocks:
                try:
                    for entity in block:
                        yield entity
                        if entity.dxftype() == "INSERT":
                            try:
                                for attrib in entity.attribs:
                                    yield attrib
                            except Exception:
                                pass
                except Exception:
                    # Keep scanning remaining blocks
                    pass
        except Exception:
            pass

    @staticmethod
    def _normalize_for_match(text):
        from .arabic_filter import ArabicSmartFilter

        value = ArabicSmartFilter.sanitize_mtext(text or "")
        value = re.sub(r"\s+", " ", value).strip().lower()
        return value

    @staticmethod
    def _build_formatting_aware_pattern(target):
        target = str(target or "").strip()
        if not target:
            return None

        # Allow optional AutoCAD formatting tokens/spaces between visible characters.
        gap = r"(?:\s+|\\P|\\[A-Za-z][^;]*;|\{|\})*"
        parts = []
        for ch in target:
            if ch.isspace():
                parts.append(gap)
            else:
                parts.append(re.escape(ch) + gap)
        try:
            return re.compile("".join(parts), re.IGNORECASE)
        except re.error:
            return None

    def _entity_text_matches(self, raw_text, target, pattern):
        raw_text = decode_dxf_text(raw_text or "")
        if target in raw_text:
            return True
        if pattern and pattern.search(raw_text):
            return True
        return self._normalize_for_match(target) in self._normalize_for_match(raw_text)

    def _replace_in_raw_text(self, raw_text, target, replacement, pattern):
        raw_text = decode_dxf_text(raw_text or "")
        normalized_target = self._normalize_for_match(target)
        normalized_raw = self._normalize_for_match(raw_text)

        # Full logical match: replace entire content (safe fallback for heavy formatting).
        if normalized_raw == normalized_target:
            return replacement, True

        if target in raw_text:
            return raw_text.replace(target, replacement), True

        if pattern and pattern.search(raw_text):
            return pattern.sub(replacement, raw_text, count=1), True

        # Partial normalized match but no exact raw segment found.
        if normalized_target and normalized_target in normalized_raw:
            return replacement if normalized_raw == normalized_target else raw_text, normalized_raw == normalized_target

        return raw_text, False

    def extract_unique_lines(self, filepath):
        unique_lines = []
        if ezdxf is None:
            return unique_lines
        try:
            doc = self._read_doc_with_fallback(filepath)
            if doc is None:
                return unique_lines

            seen = set()
            for entity in self._iter_text_entities(doc):
                try:
                    text_val = ""
                    if entity.dxftype() in ["TEXT", "ATTRIB", "ATTDEF"]:
                        text_val = decode_dxf_text(entity.dxf.text).strip()
                    elif entity.dxftype() == "MTEXT":
                        text_val = decode_dxf_text(entity.text).strip()

                    if text_val and text_val not in seen:
                        seen.add(text_val)
                        unique_lines.append(text_val)
                except Exception:
                    # Corrupted entities should never stop extraction.
                    pass
        except Exception:
            pass
        return unique_lines

    def process_dxf(self, fn, fp, words):
        if ezdxf is None:
            return 0
        local_count = 0
        try:
            doc = self._read_doc_with_fallback(fp)
            if doc is None:
                return 0

            for w_old in words:
                w_old_clean = w_old.strip()
                if not w_old_clean:
                    continue

                word_found = False
                for entity in self._iter_text_entities(doc):
                    try:
                        if entity.dxftype() in ["TEXT", "ATTRIB", "ATTDEF"]:
                            if self._normalize_for_match(entity.dxf.text) == self._normalize_for_match(w_old_clean):
                                word_found = True
                                break
                        elif entity.dxftype() == "MTEXT":
                            if self._normalize_for_match(entity.text) == self._normalize_for_match(w_old_clean):
                                word_found = True
                                break
                    except Exception:
                        pass

                if word_found:
                    if w_old_clean not in self.tool.learned_rules:
                        self.tool.user_decision = None
                        self.tool.wait_event.clear()
                        self.tool.app.after(0, lambda f=fn, wd=w_old_clean: self.tool.ask_user_dialog(f, wd, "الكلمة موجودة في خريطة الأوتوكاد (DXF)"))
                        self.tool.wait_event.wait()
                        self.tool.learned_rules[w_old_clean] = self.tool.user_decision
                        self.tool.save_learned_rules()
                        self.tool.app.after(0, lambda w=w_old_clean: self.tool.update_listbox_item(w))

                    decision = self.tool.learned_rules[w_old_clean]
                    if decision["action"] == "skip":
                        continue
                    w_new = decision["text"]
                    local_count += self.replace_in_dxf(doc, fp, w_old_clean, w_new)

            if local_count > 0:
                self.tool.log(f"📐 تم التعديل الجذري في خريطة DXF: {fn}")
        except Exception as e:
            self.tool.log(f"❌ خطأ في DXF {fn}: {e}")
        return local_count

    def replace_in_dxf(self, doc, fp, target_word, new_word):
        """
        Ultimate keyword fix: no literal string match. Hunt TEXT/MTEXT entities whose
        cleaned text (tags stripped) contains ALL required location keywords together, then
        overwrite the whole entity with the fixed location string. User-provided
        target_word/new_word are ignored for this block (batch still triggers this path).
        """
        if doc is None:
            return 0

        modified_count = 0
        longest_mtext_clean = ""
        # Must appear together in the same entity's clean text (survives \\P/line splits).
        unique_keywords = ["أحواز وجدة الجنوبية", "مستفركي"]
        default_new_string = "عمالة وجدة أنكاد  جماعة مستفركي دوار القساقسة"

        def keywords_hit(clean_copy):
            if not clean_copy:
                return False
            return all(
                self._normalize_for_match(k) in clean_copy
                for k in unique_keywords
            )

        # 1) Loop all text entities: normalize, keyword-detect, full overwrite.
        for entity in self._iter_text_entities(doc):
            try:
                if entity.dxftype() == "TEXT":
                    original_raw_text = decode_dxf_text(entity.dxf.text)
                    clean_copy = self._normalize_for_match(original_raw_text)
                    if "الكائن ب" in original_raw_text:
                        new_string = "الكائن ب :\\Pعمالة وجدة أنكاد  جماعة مستفركي دوار القساقسة"
                    else:
                        new_string = default_new_string
                    # Verbose debug logging for suspected administrative/location lines.
                    if (
                        hasattr(self.tool, "log")
                        and len(original_raw_text) > 15
                        and ("وجدة" in original_raw_text or "اقليم" in original_raw_text or "عمالة" in original_raw_text)
                    ):
                        self.tool.log(f"   📥 [أوتوكاد خام]: {repr(original_raw_text)}")
                        self.tool.log(f"   🧹 [بعد التنظيف]: {repr(clean_copy)}")
                        if keywords_hit(clean_copy):
                            self.tool.log("   ✅ [تطابق ناجح] سيتم استبدال هذا الكيان!")
                    if keywords_hit(clean_copy) and new_string.strip():
                        entity.dxf.text = encode_dxf_text(new_string)
                        modified_count += 1
                elif entity.dxftype() == "MTEXT":
                    original_raw_text = decode_dxf_text(entity.text)
                    clean_copy = self._normalize_for_match(original_raw_text)
                    if "الكائن ب" in original_raw_text:
                        new_string = "الكائن ب :\\Pعمالة وجدة أنكاد  جماعة مستفركي دوار القساقسة"
                    else:
                        new_string = default_new_string
                    # Verbose debug logging for suspected administrative/location lines.
                    if (
                        hasattr(self.tool, "log")
                        and len(original_raw_text) > 15
                        and ("وجدة" in original_raw_text or "اقليم" in original_raw_text or "عمالة" in original_raw_text)
                    ):
                        self.tool.log(f"   📥 [أوتوكاد خام]: {repr(original_raw_text)}")
                        self.tool.log(f"   🧹 [بعد التنظيف]: {repr(clean_copy)}")
                        if keywords_hit(clean_copy):
                            self.tool.log("   ✅ [تطابق ناجح] سيتم استبدال هذا الكيان!")
                    if len(clean_copy) > len(longest_mtext_clean):
                        longest_mtext_clean = clean_copy
                    if keywords_hit(clean_copy) and new_string.strip():
                        entity.text = new_string  # For MTEXT
                        modified_count += 1
            except Exception:
                # Never stop on a single corrupted entity.
                pass

        if modified_count <= 0:
            # Debug mode: show the clean copy of the longest MTEXT entity.
            debug_msg = longest_mtext_clean if longest_mtext_clean else "no mtext clean copy found"
            try:
                print(f"[DXF DEBUG] longest MTEXT clean copy: {debug_msg}")
            except Exception:
                pass
            if hasattr(self.tool, "log"):
                self.tool.log(f"🔎 DXF DEBUG (longest MTEXT clean): {debug_msg}")
            return 0

        # 2) Save with encoding + robust fallback.
        if hasattr(self.tool.app, "hist_mgr"):
            self.tool.app.hist_mgr.record_before(fp)

        # Force Arabic Windows code page so AutoCAD decodes text correctly.
        try:
            doc.header["$DWGCODEPAGE"] = "ANSI_1256"
        except Exception:
            if "$DWGCODEPAGE" in doc.header:
                doc.header["$DWGCODEPAGE"] = "ANSI_1256"
        if "$SYSCODEPAGE" in doc.header:
            doc.header["$SYSCODEPAGE"] = "ANSI_1256"
        try:
            std_style = doc.styles.get("Standard")
            if std_style is not None:
                std_style.dxf.font = "Arial"
        except Exception:
            pass

        try:
            try:
                doc.save(fp, encoding="cp1256")
            except TypeError:
                # Some ezdxf versions do not accept encoding in save()
                doc.save(fp)
            except PermissionError as pe:
                self.tool.log(f"⚠️ تعذر الحفظ المباشر (الملف مفتوح غالباً): {pe}")
                raise
        except Exception:
            # Validation fallback: write to temp first then replace
            try:
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".dxf")
                tmp_path = tmp.name
                tmp.close()
                try:
                    doc.header["$DWGCODEPAGE"] = "ANSI_1256"
                except Exception:
                    if "$DWGCODEPAGE" in doc.header:
                        doc.header["$DWGCODEPAGE"] = "ANSI_1256"
                if "$SYSCODEPAGE" in doc.header:
                    doc.header["$SYSCODEPAGE"] = "ANSI_1256"
                try:
                    std_style = doc.styles.get("Standard")
                    if std_style is not None:
                        std_style.dxf.font = "Arial"
                except Exception:
                    pass
                try:
                    doc.saveas(tmp_path, encoding="cp1256")
                except TypeError:
                    doc.saveas(tmp_path)
                # If temp write succeeded, attempt final overwrite.
                import os
                os.replace(tmp_path, fp)
            except PermissionError as pe:
                self.tool.log(f"❌ فشل الحفظ: الملف قيد الاستخدام من AutoCAD أو ليس لديك صلاحية ({pe})")
                return 0
            except Exception as se:
                self.tool.log(f"❌ فشل حفظ DXF بعد التعديل: {se}")
                return 0

        if hasattr(self.tool.app, "hist_mgr"):
            self.tool.app.hist_mgr.record_after(fp)

        return modified_count

    def quick_fix_oujda_file(self, fp):
        if ezdxf is None:
            return False
        try:
            try:
                doc = ezdxf.readfile(fp, encoding="cp1256")
            except Exception:
                try:
                    doc, _ = recover.readfile(fp, encoding="cp1256")
                except Exception:
                    doc = self._read_doc_with_fallback(fp)
            if doc is None:
                return False

            modified = 0
            file_name = getattr(fp, "name", fp)
            self.tool.log("=====================================")
            self.tool.log(f"🚀 بدء التشخيص الدقيق للملف: {file_name}")

            for entity in self._iter_text_entities(doc):
                try:
                    if entity.dxftype() in ["TEXT", "MTEXT"]:
                        original_text = decode_dxf_text(entity.dxf.text if entity.dxftype() == "TEXT" else entity.text)

                        # Monitor any entity that contains location keywords
                        if "وجدة" in original_text or "مستفركي" in original_text:
                            self.tool.log("\n--- 🔍 فحص كيان مشتبه به ---")
                            self.tool.log(f"📌 نوع الكيان (Type): {entity.dxftype()}")
                            self.tool.log(f"📥 النص الخام (Raw): {repr(original_text)}")

                            if "أحواز وجدة الجنوبية" in original_text and "مستفركي" in original_text:
                                self.tool.log("🎯 [تطابق ناجح]: تم العثور على البصمة القديمة!")

                                if "الكائن ب" in original_text:
                                    new_text = "الكائن ب :\\Pعمالة وجدة أنكاد  جماعة مستفركي دوار القساقسة"
                                    self.tool.log("🔄 [القرار]: سيتم الاستبدال مع عكس الترتيب (الكائن ب أولاً)")
                                else:
                                    new_text = "عمالة وجدة أنكاد  جماعة مستفركي دوار القساقسة"
                                    self.tool.log("🔄 [القرار]: سيتم الاستبدال كسطر واحد (بدون الكائن ب)")

                                self.tool.log(f"📤 [النص الجديد الذي سيُحقن]: {repr(new_text)}")

                                if entity.dxftype() == "TEXT":
                                    entity.dxf.text = new_text
                                else:
                                    entity.text = new_text
                                modified += 1
                                self.tool.log("✅ [تم التعديل بنجاح]")
                            else:
                                self.tool.log("⚠️ [تجاهل]: الكيان لا يحتوي على الجملة القديمة المستهدفة.")
                except Exception:
                    pass

            if modified <= 0:
                self.tool.log("🏁 النتيجة: لم يتم العثور على أي نص يحتاج للتعديل.")
                return False

            if "$DWGCODEPAGE" in doc.header:
                doc.header["$DWGCODEPAGE"] = "ANSI_1256"
            try:
                try:
                    doc.save(fp, encoding="cp1256")
                except TypeError:
                    doc.save(fp)
            except Exception:
                import os
                import tempfile
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".dxf")
                tmp_path = tmp.name
                tmp.close()
                if "$DWGCODEPAGE" in doc.header:
                    doc.header["$DWGCODEPAGE"] = "ANSI_1256"
                try:
                    doc.saveas(tmp_path, encoding="cp1256")
                except TypeError:
                    doc.saveas(tmp_path)
                os.replace(tmp_path, fp)

            self.tool.log("💾 تم حفظ الملف بنجاح مع التعديلات.")
            self.tool.log("=====================================")
            return True
        except Exception as e:
            self.tool.log(f"❌ خطأ فادح: {e}")
            return False
