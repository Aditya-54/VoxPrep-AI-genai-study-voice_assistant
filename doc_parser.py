import csv
import logging
import os

from PIL import Image
from pypdf import PdfReader

from vision import DocumentError, read_image

# Set up logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".txt", ".md", *IMAGE_EXTENSIONS)

MAX_SCANNED_PAGES = 10  # each scanned page costs one AI request
MAX_SHEET_ROWS = 5000
ROWS_CHUNK_WORDS = 250


def chunk_text(text: str, chunk_size_words: int = 350, overlap_words: int = 70) -> list[str]:
    """Chunks text by words with a specified overlap."""
    words = text.split()
    chunks = []
    
    if len(words) <= chunk_size_words:
        return [" ".join(words)]
        
    start = 0
    while start < len(words):
        end = start + chunk_size_words
        chunk = words[start:end]
        chunks.append(" ".join(chunk))
        
        if end >= len(words):
            break
        start += (chunk_size_words - overlap_words)
        
    return chunks


def _make_chunks(filename: str, page_number: int, texts: list[str]) -> list[dict]:
    """Wraps chunk texts from one page, slide or sheet with their metadata."""
    return [
        {
            "text": text,
            "metadata": {"source_file": filename, "page_number": page_number, "chunk_index": idx},
        }
        for idx, text in enumerate(texts)
        if text.strip()
    ]


def _read_scanned_page(page) -> str:
    """Reads a PDF page that has no text layer, using its largest embedded image."""
    images = [img.image for img in page.images if img.image is not None]
    if not images:
        return ""
    return read_image(max(images, key=lambda im: im.width * im.height))


def parse_pdf(file_path: str) -> list[dict]:
    """Parses a PDF page by page, reading scanned pages with the vision model."""
    chunks_data = []
    filename = os.path.basename(file_path)

    try:
        reader = PdfReader(file_path)
        page_texts = [" ".join((page.extract_text() or "").split()) for page in reader.pages]

        scanned = [i for i, text in enumerate(page_texts) if not text and len(reader.pages[i].images) > 0]
        if len(scanned) > MAX_SCANNED_PAGES:
            raise DocumentError(
                f"This PDF has {len(scanned)} scanned pages and the limit is {MAX_SCANNED_PAGES}. "
                "Please split it into smaller files."
            )
        for i in scanned:
            page_texts[i] = " ".join(_read_scanned_page(reader.pages[i]).split())

        for page_idx, text in enumerate(page_texts):
            if text:
                chunks_data.extend(_make_chunks(filename, page_idx + 1, chunk_text(text)))
    except DocumentError:
        raise
    except Exception as e:
        logger.error(f"Error parsing PDF '{file_path}': {e}")
        raise DocumentError("This PDF could not be read. It may be damaged or password-protected.") from e

    return chunks_data


def parse_image(file_path: str) -> list[dict]:
    """Reads a photo of notes, a book page or a question paper."""
    try:
        with Image.open(file_path) as image:
            text = read_image(image)
    except (OSError, Image.DecompressionBombError) as e:
        raise DocumentError("This image is damaged or too large to read.") from e
    return _make_chunks(os.path.basename(file_path), 1, chunk_text(text)) if text else []


def parse_text(file_path: str) -> list[dict]:
    """Parses plain text and Markdown files."""
    with open(file_path, "rb") as f:
        text = _decode(f.read())
    return _make_chunks(os.path.basename(file_path), 1, chunk_text(text)) if text.strip() else []


def _decode(raw: bytes) -> str:
    """Decodes text saved as UTF-8 or, commonly from Excel on Windows, cp1252."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _rows_to_texts(rows, title: str) -> list[str]:
    """
    Turns table rows into chunks of "Header: value" text, so each row still makes sense
    on its own. The first non-empty row is treated as the header.
    """
    header = None
    texts, current, word_count, row_count = [], [], 0, 0

    for row in rows:
        cells = ["" if c is None else " ".join(str(c).split()) for c in row]
        if not any(cells):
            continue
        row_count += 1
        if row_count > MAX_SHEET_ROWS:
            raise DocumentError(f"'{title}' has more than {MAX_SHEET_ROWS} rows. Please split it into smaller files.")
        if header is None:
            header = cells
            continue
        line = "; ".join(
            f"{header[i]}: {c}" if i < len(header) and header[i] else c for i, c in enumerate(cells) if c
        )
        words = len(line.split())
        if current and word_count + words > ROWS_CHUNK_WORDS:
            texts.append(f"{title}. " + ". ".join(current))
            current, word_count = [], 0
        current.append(line)
        word_count += words

    if header and not current and not texts:
        current = ["; ".join(c for c in header if c)]  # the sheet has only one row
    if current:
        texts.append(f"{title}. " + ". ".join(current))
    return texts


def parse_spreadsheet(file_path: str) -> list[dict]:
    """Parses XLSX and CSV files. Each sheet counts as a page."""
    filename = os.path.basename(file_path)

    if file_path.lower().endswith(".csv"):
        with open(file_path, "rb") as f:
            lines = _decode(f.read()).splitlines()
        return _make_chunks(filename, 1, _rows_to_texts(csv.reader(lines), os.path.splitext(filename)[0]))

    import openpyxl
    try:
        workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    except Exception as e:
        logger.error(f"Error opening spreadsheet '{file_path}': {e}")
        raise DocumentError("This spreadsheet could not be read. It may be damaged or password-protected.") from e
    try:
        chunks_data = []
        for idx, sheet in enumerate(workbook.worksheets, 1):
            rows = sheet.iter_rows(values_only=True)
            chunks_data.extend(_make_chunks(filename, idx, _rows_to_texts(rows, sheet.title)))
        return chunks_data
    finally:
        workbook.close()  # otherwise Windows keeps the file locked


def parse_docx(file_path: str) -> list[dict]:
    """Parses DOCX page by page (approximated by grouping text into ~350-word pages)."""
    chunks_data = []
    filename = os.path.basename(file_path)
    
    try:
        import docx
        doc = docx.Document(file_path)
        
        # Gather all text from paragraphs and tables
        full_text_list = []
        for para in doc.paragraphs:
            if para.text.strip():
                full_text_list.append(para.text.strip())
                
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text.strip():
                        full_text_list.append(cell.text.strip())
                        
        full_text = " ".join(full_text_list)
        words = full_text.split()
        
        # Approximate pages by grouping every 350 words as a "page"
        words_per_page = 350
        total_pages = max(1, len(words) // words_per_page + (1 if len(words) % words_per_page > 0 else 0))
        
        for page_idx in range(total_pages):
            start_word = page_idx * words_per_page
            end_word = start_word + words_per_page
            page_words = words[start_word:end_word]
            page_text = " ".join(page_words)
            
            if not page_text.strip():
                continue
                
            page_chunks = chunk_text(page_text)
            for chunk_idx, chunk in enumerate(page_chunks):
                chunks_data.append({
                    "text": chunk,
                    "metadata": {
                        "source_file": filename,
                        "page_number": page_idx + 1,
                        "chunk_index": chunk_idx
                    }
                })
    except ImportError:
        logger.error("python-docx not installed. Cannot parse DOCX files.")
    except Exception as e:
        logger.error(f"Error parsing DOCX '{file_path}': {e}")
        
    return chunks_data


def parse_pptx(file_path: str) -> list[dict]:
    """Parses PPTX slides (each slide counts as a page/slide number)."""
    chunks_data = []
    filename = os.path.basename(file_path)
    
    try:
        import pptx
        prs = pptx.Presentation(file_path)
        
        for slide_idx, slide in enumerate(prs.slides):
            slide_text_list = []
            
            # Extract text from shapes
            for shape in slide.shapes:
                if hasattr(shape, "text_frame") and shape.text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        for run in paragraph.runs:
                            if run.text.strip():
                                slide_text_list.append(run.text.strip())
            
            slide_text = " ".join(slide_text_list)
            if not slide_text.strip():
                continue
                
            slide_chunks = chunk_text(slide_text)
            for chunk_idx, chunk in enumerate(slide_chunks):
                chunks_data.append({
                    "text": chunk,
                    "metadata": {
                        "source_file": filename,
                        "page_number": slide_idx + 1,  # Slide number
                        "chunk_index": chunk_idx
                    }
                })
    except ImportError:
        logger.error("python-pptx not installed. Cannot parse PPTX files.")
    except Exception as e:
        logger.error(f"Error parsing PPTX '{file_path}': {e}")
        
    return chunks_data


def parse_document(file_path: str) -> list[dict]:
    """General function to parse document depending on extension."""
    ext = os.path.splitext(file_path)[1].lower()
    
    if ext == ".pdf":
        return parse_pdf(file_path)
    elif ext == ".docx":
        return parse_docx(file_path)
    elif ext == ".pptx":
        return parse_pptx(file_path)
    elif ext in (".xlsx", ".csv"):
        return parse_spreadsheet(file_path)
    elif ext in (".txt", ".md"):
        return parse_text(file_path)
    elif ext in IMAGE_EXTENSIONS:
        return parse_image(file_path)
    else:
        logger.warning(f"Unsupported file format '{ext}' for file: '{file_path}'")
        return []


if __name__ == "__main__":
    # Test script locally
    test_pdf = os.path.join("data", "ethicsds.pdf")
    if os.path.exists(test_pdf):
        print(f"Testing document parser on: {test_pdf}")
        res = parse_document(test_pdf)
        print(f"Parsed {len(res)} chunks successfully.")
        if res:
            print("First chunk sample metadata:", res[0]["metadata"])
            print("First chunk text sample:", res[0]["text"][:150] + "...")
