import json
import os
import random
import re
import unicodedata
import logging
import numpy as np
from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer
import chromadb
from groq import BadRequestError, Groq, GroqError, RateLimitError

from llm import DEFAULT_GROQ_MODEL, SHORT_ANSWER_MAX_TOKENS, model_options

# Set up logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# Load environment variables from absolute path
script_dir = os.path.dirname(os.path.abspath(__file__))
load_dotenv(dotenv_path=os.path.join(script_dir, '.env'))

# Configuration
VECTOR_DB_DIR = "vector_store"
COLLECTION_NAME = "course_notes"
EMBEDDING_MODEL_NAME = "all-MiniLM-L6-v2"

# Markers that are dense in bibliographies and rare in teaching text
REFERENCE_MARKER = re.compile(r"\[\d+\]|\bpp\.|\bvol\.|\bno\.|\bProc\.|\bet al\.|doi:", re.IGNORECASE)
MAX_REFERENCE_DENSITY = 0.05  # markers per word; above this the chunk is a reference list
MAX_NUMBER_DENSITY = 0.20     # share of words containing digits; above this it is mostly a table
MIN_CHUNK_WORDS = 25
RECENT_PAGE_LIMIT = 10


class QuestionGenerator:
    def __init__(self):
        # 1. Initialize Groq Client
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            logger.warning("GROQ_API_KEY not found in environment variables. Groq API calls will fail.")
            self.groq_client = None
        else:
            self.groq_client = Groq(api_key=api_key)
            
        self.model_name = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
        
        # 2. Lazy load Embedding Model and Chroma Client to make initialization faster
        self._embedding_model = None
        self._chroma_client = None
        self._collection = None

    @property
    def embedding_model(self):
        if self._embedding_model is None:
            logger.info(f"Loading local embedding model '{EMBEDDING_MODEL_NAME}' for question generation...")
            self._embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)
        return self._embedding_model

    @property
    def collection(self):
        if self._chroma_client is None:
            logger.info(f"Connecting to Chroma at '{VECTOR_DB_DIR}'...")
            self._chroma_client = chromadb.PersistentClient(path=VECTOR_DB_DIR)
            
        if self._collection is None:
            # We use get_collection since we assume ingest.py has already run.
            try:
                self._collection = self._chroma_client.get_collection(name=COLLECTION_NAME)
            except Exception as e:
                logger.error(f"Collection '{COLLECTION_NAME}' not found. Have you run ingest.py? Error: {e}")
                self._collection = None
        return self._collection

    def get_available_topics(self) -> list[str]:
        """
        Retrieves a list of source filenames / topics stored in Chroma.
        This helps when weighting topics or displaying them to the user.
        """
        coll = self.collection
        if not coll or coll.count() == 0:
            return []
        
        # Fetch metadata to see what source files exist
        results = coll.get(include=["metadatas"])
        metadatas = results.get("metadatas", [])
        
        # Syllabuses and past papers describe the exam rather than teach, so never quiz from them
        import db
        excluded = {name for name, kind in db.get_doc_types().items() if kind != "notes"}

        # Group by source_file to treat each PDF filename as a primary topic
        topics = set()
        for meta in metadatas:
            if "source_file" in meta and meta["source_file"] not in excluded:
                topics.add(meta["source_file"])
                
        return list(topics)

    def generate_question(self, topic_or_chapter: str | None = None) -> dict:
        """
        Picks a chunk of the material, asks Groq for a question with a supporting quote,
        verifies that quote, and returns the question and source info.
        
        Returns:
            dict: {
                'question': str,
                'source_chunk': str,
                'source_metadata': dict,
                'status': 'success' | 'error',
                'message': str
            }
        """
        if not self.groq_client:
            return {
                "status": "error",
                "message": "Groq API key not set. Please add GROQ_API_KEY to your .env file."
            }
            
        coll = self.collection
        if not coll or coll.count() == 0:
            return {
                "status": "error",
                "message": f"Vector database collection '{COLLECTION_NAME}' is empty. Please run ingest.py first."
            }

        # If no specific topic is requested, pick a weighted one based on accuracy if available
        if not topic_or_chapter:
            available_topics = self.get_available_topics()
            if not available_topics:
                return {
                    "status": "error",
                    "message": "There are no study notes to quiz from yet. Please upload some in the Library."
                }
            else:
                # Weighted selection based on historical accuracy
                import db
                try:
                    stats = {s["topic"]: s["accuracy"] for s in db.get_topic_stats()}
                except Exception as e:
                    logger.warning(f"Could not load database stats for weighted selection: {e}. Falling back to uniform choice.")
                    stats = {}
                
                weights = []
                for topic in available_topics:
                    # Retrieve accuracy if exists, else default to 0.0 (highest priority weight 1.0)
                    acc = stats.get(topic, 0.0)
                    # Convert accuracy percentage to 0..1 weight, e.g. 100% accuracy => weight 0.1, 0% accuracy => weight 1.0
                    weight = max(0.1, 1.0 - (acc / 100.0))
                    weights.append(weight)
                    
                topic_or_chapter = random.choices(available_topics, weights=weights, k=1)[0]
                logger.info(f"No topic specified. Selected topic: '{topic_or_chapter}' using weights: {list(zip(available_topics, [round(w, 2) for w in weights]))}")

        # 1. Candidate chunks: every chunk of the chosen file, so the whole document gets
        # covered. A free-text topic falls back to similarity search.
        if topic_or_chapter in self.get_available_topics():
            results = coll.get(where={"source_file": topic_or_chapter}, include=["documents", "metadatas"])
            documents = results.get("documents", [])
            metadatas = results.get("metadatas", [])
        else:
            query_emb = self.embedding_model.encode([topic_or_chapter]).tolist()
            results = coll.query(query_embeddings=query_emb, n_results=min(15, coll.count()))
            documents = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]

        if not documents:
            return {
                "status": "error",
                "message": f"No content found for topic '{topic_or_chapter}' in the database."
            }

        # 1b. Weighted order: weak or untested pages first, tables and recent pages last.
        chunk_order = self._weighted_chunk_order(documents, metadatas)

        # 1c. Recent-question avoidance: fetch recently asked questions for this topic so the
        # generation prompt can steer away from duplicates, and pre-embed them for a
        # similarity guard on the freshly generated question (no extra Groq calls either way).
        import db as _db
        try:
            recent_questions = _db.get_recent_questions(topic_or_chapter, limit=5)
        except Exception as e:
            logger.warning(f"Could not load recent questions for de-duplication: {e}")
            recent_questions = []
        recent_embeddings = self.embedding_model.encode(recent_questions) if recent_questions else []

        # 2. Try a few chunks until one yields a grounded, non-repeated question
        fallback = None
        for chunk_idx in chunk_order[:3]:
            selected_chunk = documents[chunk_idx]
            selected_meta = metadatas[chunk_idx]

            try:
                question, evidence = self._generate_grounded_question(
                    selected_chunk, topic_or_chapter, recent_questions
                )
            except RateLimitError as e:
                logger.error(f"Groq rate limit reached: {e}")
                return {"status": "error", "message": "The AI usage limit has been reached. Please try again later."}
            except (BadRequestError, ValueError) as e:
                # Malformed JSON from the model: worth another try on a different chunk
                logger.warning(f"Unusable question response: {e}")
                # A rejected request (as opposed to bad JSON) will not succeed on retry
                if isinstance(e, BadRequestError) and "json" not in str(e).lower():
                    return {"status": "error", "message": "The AI service rejected the request. Check the backend log."}
                continue
            except GroqError as e:
                logger.error(f"Error calling Groq API for question generation: {e}")
                return {"status": "error", "message": "The AI service is unavailable right now. Please try again."}

            if not question:
                logger.info("Model found nothing worth asking in this chunk. Trying another...")
                continue

            if self._is_near_duplicate(question, recent_embeddings):
                logger.info("Question is too close to a recent one. Trying another chunk...")
                continue

            result = {
                "question": question,
                "source_chunk": selected_chunk,
                "source_metadata": selected_meta,
                "status": "success",
                "message": "Question generated and verified successfully."
            }
            if self._evidence_in_text(evidence, selected_chunk):
                return result

            logger.info("Supporting quote was not found in the source text. Trying another chunk...")
            fallback = fallback or {
                **result,
                "message": "Question generated (warning: its supporting quote could not be verified)."
            }

        return fallback or {
            "status": "error",
            "message": "Could not find a good question this time. Please try again."
        }

    def _weighted_chunk_order(self, documents: list[str], metadatas: list[dict]) -> list[int]:
        """
        Weighted shuffle of chunk indices. Weak or untested pages come first, while pages
        asked about recently, tables and fragments come last. Reference lists are dropped
        unless nothing else is left. No LLM calls.
        """
        import db as _db
        try:
            page_stats = {(s["source_file"], s["page_number"]): s["accuracy"] for s in _db.get_page_stats()}
            recent_pages = {
                (a["source_file"], a["page_number"]) for a in _db.get_all_attempts(limit=RECENT_PAGE_LIMIT)
            }
        except Exception as e:
            logger.warning(f"Could not load page stats for weighted chunk selection: {e}")
            page_stats, recent_pages = {}, set()

        candidates = []
        for idx, (doc, meta) in enumerate(zip(documents, metadatas)):
            words = doc.split()
            if not words or len(REFERENCE_MARKER.findall(doc)) / len(words) >= MAX_REFERENCE_DENSITY:
                continue

            key = (meta.get("source_file"), meta.get("page_number"))
            weight = max(0.1, 1.0 - (page_stats.get(key, 0.0) / 100.0))
            if key in recent_pages:
                weight *= 0.3
            number_density = sum(any(ch.isdigit() for ch in w) for w in words) / len(words)
            if number_density >= MAX_NUMBER_DENSITY or len(words) < MIN_CHUNK_WORDS:
                weight *= 0.1
            candidates.append((idx, weight))

        if not candidates:
            candidates = [(idx, 1.0) for idx in range(len(documents))]

        # Weighted shuffle without replacement: a larger weight tends to draw a larger key.
        candidates.sort(key=lambda c: random.random() ** (1.0 / c[1]), reverse=True)
        return [idx for idx, _ in candidates]

    def _is_near_duplicate(self, question: str, recent_embeddings, threshold: float = 0.92) -> bool:
        """
        Checks the freshly generated question against recently asked questions using
        embedding cosine similarity, to avoid re-asking near-identical rephrasings.
        Uses the embedding model already loaded for retrieval - adds no Groq calls.
        """
        if recent_embeddings is None or len(recent_embeddings) == 0:
            return False

        q_emb = self.embedding_model.encode([question])[0]
        for emb in recent_embeddings:
            sim = float(np.dot(q_emb, emb) / ((np.linalg.norm(q_emb) * np.linalg.norm(emb)) + 1e-8))
            if sim >= threshold:
                return True
        return False

    def _generate_grounded_question(
        self, context: str, topic: str, avoid_questions: list[str]
    ) -> tuple[str, str]:
        """
        Asks the model for one question plus the exact quote that answers it, in a single
        call. Returns (question, evidence), or ("", "") if the text has nothing worth asking.
        """
        avoid_block = ""
        if avoid_questions:
            formatted = "\n".join(f'- "{q}"' for q in avoid_questions)
            avoid_block = f"\nRecently asked questions (do not repeat or reword these):\n{formatted}\n"

        prompt = f"""You are an expert exam designer. Write ONE exam question that tests understanding of the text below.

Good questions ask why something happens, how something works, how two ideas differ, or what would follow if something changed.

Rules:
1. The question must be fully answerable using ONLY the text. Do not use outside knowledge.
2. Never ask the student to recall counts, measurements, table values, dates, dataset sizes or equipment models.
3. Never ask about authors, lecturers, course codes, page headers, figure or table numbers, or references.
4. The question must make sense to a student who cannot see the text. Do not write "according to the text" or "in the passage".
5. Ask one thing only, in at most 35 words, in plain language that is easy to understand when read aloud.
6. If the text is mostly references, tables, or too garbled to ask a good question, set "usable" to false.

Topic: {topic}
{avoid_block}
Text:
\"\"\"
{context}
\"\"\"

Output ONLY a JSON object:
{{
  "usable": true or false,
  "question": "the question, or an empty string",
  "evidence": "one sentence copied exactly from the text that answers the question, or an empty string"
}}"""

        response = self.groq_client.chat.completions.create(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=SHORT_ANSWER_MAX_TOKENS,
            response_format={"type": "json_object"},
            **model_options(self.model_name)
        )
        data = json.loads(response.choices[0].message.content or "")
        if not isinstance(data, dict) or data.get("usable") is not True:
            return "", ""
        return str(data.get("question") or "").strip(), str(data.get("evidence") or "").strip()

    @staticmethod
    def _evidence_in_text(evidence: str, context: str) -> bool:
        """Checks that the quoted evidence really appears in the source text."""
        def normalize(text: str) -> str:
            # NFKC expands PDF ligatures; dropping punctuation ignores quote/hyphen variants
            return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).lower()

        # The model may shorten a quote with an ellipsis, so check each piece
        pieces = [p for p in (normalize(x) for x in re.split(r"\.\.\.|\u2026", evidence)) if p]
        source = normalize(context)
        return sum(len(p) for p in pieces) >= 15 and all(p in source for p in pieces)


# Quick test interface
if __name__ == "__main__":
    generator = QuestionGenerator()
    topics = generator.get_available_topics()
    print("Available topics/files:", topics)
    
    if topics:
        selected_topic = topics[0]
        print(f"\nGenerating question for topic: {selected_topic}")
        res = generator.generate_question(selected_topic)
        print("\nResult:")
        print("Question:", res.get("question"))
        print("Source file:", res.get("source_metadata", {}).get("source_file"))
        print("Page number:", res.get("source_metadata", {}).get("page_number"))
        print("Context Chunk:", res.get("source_chunk")[:200] + "...")
    else:
        print("No topics found in Chroma. Ingest some PDFs first.")
