import logging
from xml.etree import ElementTree
from zipfile import ZipFile

from .db import chat_source_lock, db, original, purge_expired_chats
from .retrieval import clear_vectors

LOG = logging.getLogger(__name__)
WORD_NAMESPACE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_DOCUMENT_XML = 12 * 1024 * 1024
MAX_DOCX_TEXT = 2 * 1024 * 1024


def docx_sections(path):
    with ZipFile(path) as archive, archive.open("word/document.xml") as stream:
        xml = stream.read(MAX_DOCUMENT_XML + 1)
    if len(xml) > MAX_DOCUMENT_XML:
        raise ValueError("Documento Word grande demais para extração.")
    root = ElementTree.fromstring(xml)
    paragraphs = ["".join(node.text or "" for node in paragraph.iter(WORD_NAMESPACE + "t"))
                  for paragraph in root.iter(WORD_NAMESPACE + "p")]
    text = "\n\n".join(paragraph.strip() for paragraph in paragraphs if paragraph.strip())
    if not text or len(text) > MAX_DOCX_TEXT:
        raise ValueError("Documento Word sem texto utilizável ou acima do limite de texto.")
    return [text[start:start + 12_000] for start in range(0, len(text), 12_000)]


def clean_chat_archives():
    purge_expired_chats()
    with db() as conn:
        pending = conn.execute("SELECT * FROM expired_chat_sources ORDER BY rowid LIMIT 100").fetchall()
    removed_files = []
    for entry in pending:
        try:
            original(entry["project"], entry["document"], entry["format"]).unlink(missing_ok=True)
        except OSError as error:
            LOG.warning("Falha ao eliminar o arquivo de uma fonte de chat: %s", type(error).__name__)
        else:
            removed_files.append(entry)
    if not removed_files:
        return
    try:
        with chat_source_lock(blocking=False):
            for entry in removed_files:
                try:
                    clear_vectors(entry["project"], entry["document"])
                except Exception as error:
                    LOG.warning("Falha na limpeza de uma fonte de chat: %s", type(error).__name__)
                    return
                with db() as conn:
                    conn.execute("DELETE FROM expired_chat_sources WHERE document=?", (entry["document"],))
    except BlockingIOError:
        # The worker is indexing a chat source. Retry after it releases the lock.
        return
