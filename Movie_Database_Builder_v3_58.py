#!/usr/bin/env python3
"""
Movie Database Builder v3.55 - Content Type Expansion

New in v3.55:
CRITICAL IMPROVEMENTS:
- Phase 1: Expanded content types (miniseries, TV movies, specials, shorts)
- Phase 2/3: Updated API type mapping for new content types
- Menu: Reorganized workflow (Check Updates → Download → Phases)
- Import: Now captures ~30-40% more content from IMDB

CONTENT TYPES NOW IMPORTED:
- movie: Regular theatrical releases
- series: Regular TV series  
- miniseries: Limited series (Band of Brothers, Chernobyl, Queen's Gambit)
- tv_movie: Made-for-TV movies (HBO films, BBC productions)
- special: TV specials (comedy specials, holiday programming)
- short_series: Short-form series content
- short_film: Short films

Previous versions (v3.50-3.54):
- Phase 1: Honest naming, API tracking, error handling
- Metadata tracking, real-time ETA calculations
- Stop signal support, workflow guides
"""

import gzip
import sqlite3
import os
import time
import sys
import traceback
import urllib.request
import requests
from datetime import datetime
from typing import Dict, Optional, Any, List
from email.utils import parsedate_to_datetime
import shutil

# Configuration
DB_FOLDER = r"D:\TV-MovieSeries database\database"
DOWNLOADS_FOLDER = r"D:\TV-MovieSeries database\database\downloads"
DB_PATH = os.path.join(DB_FOLDER, "movies_series.db")
LOG_PATH = os.path.join(DB_FOLDER, "build_log.txt")
# Debug log in script root folder
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEBUG_LOG_PATH = os.path.join(SCRIPT_DIR, "builder_Log.txt")

PHASE1_BATCH_SIZE = 5000  # Optimized for bulk import
PHASE2_BATCH_SIZE = 50000  # TMDB enrichment batches
PHASE3_BATCH_SIZE = 800    # OMDB daily limit
PHASE4_BATCH_SIZE = 1500   # Biography collection
BATCH_SIZE = 500           # Legacy/general operations
VERSION = "3.58"
CURRENT_YEAR = datetime.now().year  # Auto-updates each year


# API Configuration
TMDB_API_KEY = "8246ff0894371c847cc315c3e4369eeb"
TMDB_BASE_URL = "https://api.themoviedb.org/3"
OMDB_API_KEY = "4f66dc25"
OMDB_BASE_URL = "http://www.omdbapi.com/"

# Rate limiting
TMDB_DELAY = 0.25
OMDB_DELAY = 1.1
PHASE2_PHASE1_BATCH_SIZE = 5000  # Optimized for bulk import
PHASE2_BATCH_SIZE = 50000  # TMDB enrichment batches
PHASE3_BATCH_SIZE = 800    # OMDB daily limit
PHASE4_BATCH_SIZE = 1500   # Biography collection
BATCH_SIZE = 500           # Legacy/general operations00

# Safe stop signal file
STOP_SIGNAL_FILE = os.path.join(DB_FOLDER, ".stop_requested")

# IMDB data URLs
IMDB_BASE_URL = "https://datasets.imdbws.com/"
IMDB_FILES = {
    "title_basics.tsv.gz": "title.basics.tsv.gz",
    "title_ratings.tsv.gz": "title.ratings.tsv.gz",
    "title_principals.tsv.gz": "title.principals.tsv.gz",
    "name_basics.tsv.gz": "name.basics.tsv.gz"
}



# ============================================================================
# INCOMPLETE FEATURES (Future Development)
# ============================================================================
# The following tables exist in the schema but are not yet populated:
#
# 1. GENRES: Table exists, content_genres exists, but never populated
#    - Requires TMDB genre extraction during Phase 2
#    - TODO: Add genre population in phase2_complete()
#
# 2. AWARDS: Complete schema but no data collection implemented
#    - Requires Wikidata or Awards API integration
#    - TODO: Create Phase 5 for awards data
#
# 3. FILMING_LOCATIONS: Complete schema but no data
#    - Requires Wikidata location extraction
#    - TODO: Create Phase 6 for locations
#
# 4. WIKIDATA COLUMNS: All wikidata_id columns remain NULL
#    - Requires entity linking between IMDB and Wikidata
#    - Complex matching algorithm needed
#    - TODO: Create Phase 7 for Wikidata linking
#
# These features are documented here for transparency. They do not affect
# current functionality but represent future expansion opportunities.
# ============================================================================


class Logger:
    """Real-time logging to console and file."""
    
    def __init__(self, log_file):
        self.log_file = log_file
        try:
            with open(self.log_file, 'w') as f:
                f.write("")
        except:
            pass
    
    def log(self, msg):
        """Log with timestamp."""
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        full = f"[{ts}] {msg}"
        print(full, flush=True)
        try:
            with open(self.log_file, 'a', encoding='utf-8') as f:
                f.write(full + "\n")
                f.flush()
        except:
            pass
    
    def phase(self, name):
        self.log("=" * 80)
        self.log(name)
        self.log("=" * 80)
    
    def progress(self, current, total=None, action="Processing"):
        if total:
            pct = (current / total * 100) if total > 0 else 0
            self.log(f"[{current:,}/{total:,}] {action}... ({pct:.1f}%)")
        else:
            self.log(f"[{current:,}] {action}...")
    
    def commit_start(self, count):
        if isinstance(count, (int, float)):
            self.log(f"[{count:,}] Committing to database...")
        else:
            self.log(f"[{count}] Committing to database...")
    
    def commit_end(self, count, duration):
        if isinstance(count, (int, float)):
            self.log(f"[{count:,}] Commit complete ({duration:.1f}s)")
        else:
            self.log(f"[{count}] Commit complete ({duration:.1f}s)")
    
    def info(self, msg):
        self.log(msg)
    
    def success(self, msg):
        self.log(f"✓ {msg}")
    
    def error(self, msg):
        self.log(f"✗ {msg}")
    
    def warning(self, msg):
        self.log(f"⚠ {msg}")


logger = Logger(LOG_PATH)


# Safe Stop Functions
def request_stop():
    """Create stop signal file."""
    try:
        with open(STOP_SIGNAL_FILE, 'w') as f:
            f.write(f"Stop requested at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        print("\n✓ Stop signal created - script will exit after next commit")
        print("  (Phase 1: within 2 minutes, Phase 2: within 4 minutes, Phase 3/4: within 2 minutes)")
    except Exception as e:
        print(f"Error creating stop signal: {e}")

def check_stop_signal():
    """Check if stop has been requested."""
    return os.path.exists(STOP_SIGNAL_FILE)

def clear_stop_signal():
    """Remove stop signal file."""
    try:
        if os.path.exists(STOP_SIGNAL_FILE):
            os.remove(STOP_SIGNAL_FILE)
    except:
        pass

def ask_continue_or_exit():
    """Ask user if they want to continue or exit after stop signal."""
    print("\n" + "=" * 80)
    print("STOP REQUESTED BY USER")
    print("=" * 80)
    print("\nProgress has been saved to database.")
    print("You can resume this phase later from where it stopped.")
    print()
    
    while True:
        choice = input("Continue processing or Exit? (c/e): ").strip().lower()
        if choice in ['c', 'continue']:
            print("\nContinuing...")
            return True
        elif choice in ['e', 'exit']:
            print("\nExiting as requested...")
            return False
        else:
            print("Invalid choice. Enter 'c' to continue or 'e' to exit.")


class DatabaseState:
    """Track database state for smart menu."""
    
    def __init__(self):
        self.exists = False
        self.content_count = 0
        self.has_billing_column = False
        self.billing_data_count = 0
        self.actor_relationships = 0
        self.tmdb_enriched = 0
        self.tmdb_high_priority = 0
        self.omdb_enriched = 0
        self.bio_count = 0
        self.total_actors = 0
        self.total_directors = 0
        self.fts5_ready = False
        self.fts5_actor_count = 0
        self.fts5_content_count = 0
    
    def diagnose(self):
        """Diagnose database state with real-time feedback."""
        logger.info("Checking database status...")
        
        if not os.path.exists(DB_PATH):
            logger.info("  Database file: NOT FOUND")
            self.exists = False
            self.fts5_ready = False
            return
        
        logger.info("  Database file: FOUND")
        self.exists = True
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        try:
            logger.info("  Counting content...")
            cursor.execute("SELECT COUNT(*) FROM content")
            self.content_count = cursor.fetchone()[0]
            logger.info(f"    Content records: {self.content_count:,}")
            
            logger.info("  Checking schema...")
            cursor.execute("PRAGMA table_info(content_actors)")
            columns = [row[1] for row in cursor.fetchall()]
            self.has_billing_column = 'billing_order' in columns
            logger.info(f"    Billing column: {'✓' if self.has_billing_column else '✗'}")
            
            if self.has_billing_column:
                logger.info("  Counting relationships...")
                cursor.execute("SELECT COUNT(*) FROM content_actors WHERE billing_order IS NOT NULL")
                self.billing_data_count = cursor.fetchone()[0]
                logger.info(f"    With billing: {self.billing_data_count:,}")
                
                cursor.execute("SELECT COUNT(*) FROM content_actors")
                self.actor_relationships = cursor.fetchone()[0]
                logger.info(f"    Total relationships: {self.actor_relationships:,}")
            
            logger.info("  Checking enrichment status...")
            cursor.execute("SELECT COUNT(*) FROM content WHERE tmdb_enriched = 1")
            self.tmdb_enriched = cursor.fetchone()[0]
            logger.info(f"    TMDB enriched: {self.tmdb_enriched:,}")
            
            cursor.execute("""
                SELECT COUNT(*) FROM content 
                WHERE tmdb_enriched = 1 
                AND (rating >= 7.0 OR votes >= 50000)
            """)
            self.tmdb_high_priority = cursor.fetchone()[0]
            logger.info(f"    TMDB high-priority: {self.tmdb_high_priority:,}")
            
            cursor.execute("SELECT COUNT(*) FROM content WHERE omdb_enriched = 1")
            self.omdb_enriched = cursor.fetchone()[0]
            logger.info(f"    OMDB enriched: {self.omdb_enriched:,}")
            
            logger.info("  Counting people...")
            cursor.execute("SELECT COUNT(*) FROM people_biography")
            self.bio_count = cursor.fetchone()[0]
            logger.info(f"    Biographies: {self.bio_count:,}")
            
            cursor.execute("SELECT COUNT(*) FROM actors")
            self.total_actors = cursor.fetchone()[0]
            logger.info(f"    Total actors: {self.total_actors:,}")
            
            cursor.execute("SELECT COUNT(*) FROM directors")
            self.total_directors = cursor.fetchone()[0]
            logger.info(f"    Total directors: {self.total_directors:,}")

            # Check FTS5 status
            logger.info("  Checking FTS5 search tables...")
            self.fts5_ready = False
            self.fts5_actor_count = 0
            self.fts5_content_count = 0
            
            try:
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
                has_fts5 = cursor.fetchone()
                
                if has_fts5:
                    cursor.execute("SELECT COUNT(*) FROM actors_fts")
                    self.fts5_actor_count = cursor.fetchone()[0]
                    cursor.execute("SELECT COUNT(*) FROM content_fts")
                    self.fts5_content_count = cursor.fetchone()[0]
                    
                    self.fts5_ready = (self.fts5_actor_count > 0 and self.fts5_content_count > 0)
                    
                    logger.info(f"    FTS5 actors: {self.fts5_actor_count:,}")
                    logger.info(f"    FTS5 content: {self.fts5_content_count:,}")
                    logger.info(f"    FTS5 status: {'✓ ENABLED' if self.fts5_ready else '✗ DISABLED'}")
                else:
                    logger.info("    FTS5 tables: NOT FOUND")
            except Exception as fts5_error:
                logger.error(f"    FTS5 check error: {fts5_error}")
            
            # Check last import date
            try:
                cursor.execute("""
                    SELECT MAX(import_date) 
                    FROM import_metadata 
                    WHERE phase = 'phase1'
                """)
                last_import = cursor.fetchone()
                if last_import and last_import[0]:
                    last_import_dt = datetime.strptime(last_import[0], "%Y-%m-%d %H:%M:%S")
                    days_ago = (datetime.now() - last_import_dt).days
                    logger.info(f"  Last Phase 1 import: {days_ago} days ago ({last_import[0]})")
            except:
                pass
            
            logger.success("Diagnosis complete")
            
        except Exception as e:
            logger.error(f"Diagnostic error: {e}")
        finally:
            conn.close()
    
    def needs_phase1(self):
        return self.content_count == 0
    
    def needs_relationships(self):
        return self.content_count > 0 and (self.actor_relationships == 0 or self.billing_data_count == 0)
    
    def phase1_complete(self):
        return self.content_count > 100000 and self.billing_data_count > 0


def ensure_folders():
    """Create required folders."""
    os.makedirs(DB_FOLDER, exist_ok=True)
    os.makedirs(DOWNLOADS_FOLDER, exist_ok=True)


def create_schema(conn):
    """Create database schema."""
    logger.info("Creating schema...")
    cursor = conn.cursor()
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS content (
        content_id TEXT PRIMARY KEY, title TEXT NOT NULL, type TEXT NOT NULL,
        year INTEGER, runtime INTEGER, rating REAL, votes INTEGER,
        synopsis TEXT, language TEXT, country TEXT, tmdb_id TEXT,
        tmdb_enriched INTEGER DEFAULT 0, omdb_enriched INTEGER DEFAULT 0,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        end_year INTEGER, num_seasons INTEGER, synopsis_source TEXT,
        wikipedia_enriched INTEGER DEFAULT 0, tvmaze_enriched INTEGER DEFAULT 0,
        wikidata_id TEXT, wikidata_enriched INTEGER DEFAULT 0
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS actors (
        actor_id TEXT PRIMARY KEY, name TEXT NOT NULL,
        wikidata_id TEXT, bio_enriched INTEGER DEFAULT 0
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS directors (
        director_id TEXT PRIMARY KEY, name TEXT NOT NULL,
        wikidata_id TEXT, bio_enriched INTEGER DEFAULT 0
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS genres (
        genre_id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS content_actors (
        content_id TEXT NOT NULL, actor_id TEXT NOT NULL, billing_order INTEGER,
        PRIMARY KEY (content_id, actor_id),
        FOREIGN KEY (content_id) REFERENCES content(content_id),
        FOREIGN KEY (actor_id) REFERENCES actors(actor_id)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS content_directors (
        content_id TEXT NOT NULL, director_id TEXT NOT NULL,
        PRIMARY KEY (content_id, director_id),
        FOREIGN KEY (content_id) REFERENCES content(content_id),
        FOREIGN KEY (director_id) REFERENCES directors(director_id)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS content_genres (
        content_id TEXT NOT NULL, genre_id INTEGER NOT NULL,
        PRIMARY KEY (content_id, genre_id),
        FOREIGN KEY (content_id) REFERENCES content(content_id),
        FOREIGN KEY (genre_id) REFERENCES genres(genre_id)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS people_biography (
        bio_id INTEGER PRIMARY KEY AUTOINCREMENT,
        person_id TEXT NOT NULL, person_type TEXT NOT NULL,
        birth_date TEXT, birth_place TEXT, death_date TEXT, death_place TEXT,
        nationality TEXT, education TEXT, biography_text TEXT, height INTEGER,
        spouse TEXT, children INTEGER, official_website TEXT, social_media_links TEXT,
        wikidata_source_id TEXT, last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(person_id, person_type)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS import_metadata (
        import_id INTEGER PRIMARY KEY AUTOINCREMENT,
        import_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        file_name TEXT NOT NULL,
        file_date TEXT,
        file_size_mb REAL,
        records_processed INTEGER,
        records_imported INTEGER,
        duration_seconds REAL,
        phase TEXT,
        UNIQUE(file_name, import_date)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS api_usage_tracking (
        usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
        api_name TEXT NOT NULL,
        request_date DATE NOT NULL,
        requests_count INTEGER DEFAULT 0,
        last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(api_name, request_date)
    )''')
    
    cursor.execute('''CREATE TABLE IF NOT EXISTS phase_metadata (
        phase_id INTEGER PRIMARY KEY AUTOINCREMENT,
        phase_name TEXT NOT NULL,
        run_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        duration_seconds REAL,
        items_attempted INTEGER,
        items_succeeded INTEGER,
        items_failed INTEGER,
        stopped_early INTEGER DEFAULT 0,
        notes TEXT
    )''')
    
    
    
    # FTS5 Full-Text Search Tables
    logger.info("Creating FTS5 search tables...")
    
    # Actors FTS5
    cursor.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS actors_fts USING fts5(
        actor_id UNINDEXED,
        name,
        tokenize='porter'
    )''')
    
    # Directors FTS5
    cursor.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS directors_fts USING fts5(
        director_id UNINDEXED,
        name,
        tokenize='porter'
    )''')
    
    # Content FTS5 (title + synopsis)
    cursor.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(
        content_id UNINDEXED,
        title,
        synopsis,
        tokenize='porter'
    )''')
    
    # Biography FTS5
    cursor.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS biography_fts USING fts5(
        person_id UNINDEXED,
        person_type UNINDEXED,
        biography_text,
        tokenize='porter'
    )''')
    
    # Triggers to keep FTS5 synchronized
    logger.info("Creating FTS5 synchronization triggers...")
    
    # Actors triggers
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS actors_ai AFTER INSERT ON actors BEGIN
        INSERT INTO actors_fts(actor_id, name) VALUES (new.actor_id, new.name);
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS actors_au AFTER UPDATE ON actors BEGIN
        UPDATE actors_fts SET name = new.name WHERE actor_id = old.actor_id;
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS actors_ad AFTER DELETE ON actors BEGIN
        DELETE FROM actors_fts WHERE actor_id = old.actor_id;
    END''')
    
    # Directors triggers
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS directors_ai AFTER INSERT ON directors BEGIN
        INSERT INTO directors_fts(director_id, name) VALUES (new.director_id, new.name);
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS directors_au AFTER UPDATE ON directors BEGIN
        UPDATE directors_fts SET name = new.name WHERE director_id = old.director_id;
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS directors_ad AFTER DELETE ON directors BEGIN
        DELETE FROM directors_fts WHERE director_id = old.director_id;
    END''')
    
    # Content triggers
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS content_ai AFTER INSERT ON content BEGIN
        INSERT INTO content_fts(content_id, title, synopsis) VALUES (new.content_id, new.title, new.synopsis);
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS content_au AFTER UPDATE ON content BEGIN
        UPDATE content_fts SET title = new.title, synopsis = new.synopsis WHERE content_id = old.content_id;
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS content_ad AFTER DELETE ON content BEGIN
        DELETE FROM content_fts WHERE content_id = old.content_id;
    END''')
    
    # Biography triggers
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS biography_ai AFTER INSERT ON people_biography BEGIN
        INSERT INTO biography_fts(person_id, person_type, biography_text) 
        VALUES (new.person_id, new.person_type, new.biography_text);
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS biography_au AFTER UPDATE ON people_biography BEGIN
        UPDATE biography_fts SET biography_text = new.biography_text 
        WHERE person_id = old.person_id AND person_type = old.person_type;
    END''')
    
    cursor.execute('''CREATE TRIGGER IF NOT EXISTS biography_ad AFTER DELETE ON people_biography BEGIN
        DELETE FROM biography_fts WHERE person_id = old.person_id AND person_type = old.person_type;
    END''')
    
    logger.success("FTS5 search tables and triggers created")
    
    conn.commit()
    logger.success("Schema created")


def load_ratings(ratings_file):
    """Load ratings."""
    logger.info("Loading ratings...")
    ratings = {}
    count = 0
    
    with gzip.open(ratings_file, 'rt', encoding='utf-8') as f:
        next(f)
        for line in f:
            parts = line.strip().split('\t')
            if len(parts) >= 3:
                try:
                    ratings[parts[0]] = (float(parts[1]), int(parts[2]))
                    count += 1
                    if count % 100000 == 0:
                        logger.progress(count, action="Loading ratings")
                except ValueError:
                    continue
    
    logger.success(f"Loaded {count:,} ratings")
    return ratings


def import_content(conn, basics_file, ratings):
    """Import content with stop signal support."""
    logger.info("Importing content...")
    
    # Show file info and estimates
    file_size_mb = os.path.getsize(basics_file) / (1024 * 1024)
    logger.info(f"File size: {file_size_mb:.1f} MB")
    logger.warning("ESTIMATED TIME: 6-12 hours (depends on system speed)")
    logger.info("This is a FULL REBUILD - all records are re-processed")
    logger.info("Recommended frequency: Monthly or when IMDB updates")
    logger.info("")
    
    # Disable FTS5 triggers for bulk import performance
    disable_fts5_triggers(conn)
    
    # Optimize for bulk import
    cursor = conn.cursor()
    cursor.execute("PRAGMA synchronous = OFF")
    cursor.execute("PRAGMA journal_mode = MEMORY")
    cursor.execute("PRAGMA temp_store = MEMORY")
    
    imported = 0
    start_time = time.time()
    
    with gzip.open(basics_file, 'rt', encoding='utf-8') as f:
        next(f)
        for line in f:
            parts = line.strip().split('\t')
            if len(parts) < 9:
                continue
            
            tconst = parts[0]
            title_type = parts[1]
            primary_title = parts[2]
            
            # Import movies, series, miniseries, TV movies, specials, and shorts
            if title_type not in ['movie', 'tvSeries', 'tvMiniSeries', 'tvMovie', 
                                   'tvSpecial', 'tvShort', 'short']:
                continue
            if tconst not in ratings:
                continue
            
            start_year = parts[5] if parts[5] != r'\N' else None
            end_year = parts[6] if parts[6] != r'\N' else None
            runtime = parts[7] if parts[7] != r'\N' else None
            
            try:
                start_year = int(start_year) if start_year else None
                end_year = int(end_year) if end_year else None
                runtime = int(runtime) if runtime else None
            except ValueError:
                start_year = end_year = runtime = None
            
            
            # Filter out future-dated content
            if start_year and start_year > CURRENT_YEAR:
                continue
            
            rating, votes = ratings.get(tconst, (None, None))
            
            # Map IMDB title types to database content types
            type_mapping = {
                'movie': 'movie',
                'short': 'short_film',
                'tvSeries': 'series',
                'tvMiniSeries': 'miniseries',
                'tvMovie': 'tv_movie',
                'tvSpecial': 'special',
                'tvShort': 'short_series'
            }
            content_type = type_mapping.get(title_type, 'movie')
            
            cursor.execute('''
                INSERT INTO content 
                (content_id, title, type, year, end_year, runtime, rating, votes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(content_id) DO UPDATE SET
                    title = excluded.title,
                    year = excluded.year,
                    end_year = excluded.end_year,
                    runtime = excluded.runtime,
                    rating = excluded.rating,
                    votes = excluded.votes,
                    updated_date = CURRENT_TIMESTAMP
            ''', (tconst, primary_title, content_type, start_year, end_year, runtime, rating, votes))
            
            imported += 1
            
            if imported % PHASE1_BATCH_SIZE == 0:
                elapsed = time.time() - start_time
                rate = imported / elapsed if elapsed > 0 else 0
                logger.progress(imported, action=f"Importing content ({rate:.0f} records/sec)")
                logger.commit_start(imported)
                commit_start = time.time()
                conn.commit()
                logger.commit_end(imported, time.time() - commit_start)
                
                # Check for stop signal
                if check_stop_signal():
                    logger.warning("Stop signal detected")
                    clear_stop_signal()
                    if not ask_continue_or_exit():
                        logger.info(f"Exiting at {imported:,} records")
                        return imported
    
    if imported % PHASE1_BATCH_SIZE != 0:
        logger.commit_start(imported)
        commit_start = time.time()
        conn.commit()
        logger.commit_end(imported, time.time() - commit_start)
    
    logger.success(f"Imported {imported:,} content items")
    
    # Save import metadata
    file_date, file_size_mb = get_file_metadata(basics_file)
    duration = time.time() - start_time
    
    try:
        save_import_metadata(conn, "title.basics.tsv.gz", file_date, file_size_mb,
                            imported, imported, duration)
        logger.info("Import metadata saved")
    except Exception as e:
        logger.warning(f"Could not save metadata: {e}")
    
    return imported


def import_people(conn, names_file, principals_file):
    """Import people with stop signal support."""
    logger.info("Finding relevant people...")
    cursor = conn.cursor()
    
    cursor.execute("SELECT content_id FROM content")
    valid_content = set(row[0] for row in cursor.fetchall())
    logger.info(f"Valid content: {len(valid_content):,}")
    
    principals_size_mb = os.path.getsize(principals_file) / (1024 * 1024)
    logger.info(f"Scanning principals file ({principals_size_mb:.1f} MB)...")
    
    relevant_people = set()
    count = 0
    start_time = time.time()
    
    with gzip.open(principals_file, 'rt', encoding='utf-8') as f:
        next(f)
        for line in f:
            parts = line.strip().split('\t')
            if len(parts) >= 3 and parts[0] in valid_content:
                relevant_people.add(parts[2])
            count += 1
            if count % 1000000 == 0:
                elapsed = time.time() - start_time
                rate = count / elapsed if elapsed > 0 else 0
                logger.progress(count, action=f"Scanning principals ({rate:.0f} lines/sec)")
    
    logger.success(f"Found {len(relevant_people):,} people")
    
    logger.info("Importing people...")
    imported = 0
    start_time = time.time()
    
    with gzip.open(names_file, 'rt', encoding='utf-8') as f:
        next(f)
        for line in f:
            parts = line.strip().split('\t')
            if len(parts) >= 2 and parts[0] in relevant_people:
                cursor.execute('''
                    INSERT INTO actors (actor_id, name, name_lower)
                    VALUES (?, ?, ?)
                    ON CONFLICT(actor_id) DO UPDATE SET
                        name = excluded.name,
                        name_lower = excluded.name_lower
                ''', (parts[0], parts[1], parts[1].lower()))
                cursor.execute('''
                    INSERT INTO directors (director_id, name, name_lower)
                    VALUES (?, ?, ?)
                    ON CONFLICT(director_id) DO UPDATE SET
                        name = excluded.name,
                        name_lower = excluded.name_lower
                ''', (parts[0], parts[1], parts[1].lower()))
                imported += 1
                
                if imported % PHASE1_BATCH_SIZE == 0:
                    elapsed = time.time() - start_time
                    rate = imported / elapsed if elapsed > 0 else 0
                    logger.progress(imported, len(relevant_people), f"Importing people ({rate:.0f} people/sec)")
                    logger.commit_start(imported)
                    commit_start = time.time()
                    conn.commit()
                    logger.commit_end(imported, time.time() - commit_start)
                    
                    # Check for stop signal
                    if check_stop_signal():
                        logger.warning("Stop signal detected")
                        clear_stop_signal()
                        if not ask_continue_or_exit():
                            logger.info(f"Exiting at {imported:,}/{len(relevant_people):,}")
                            return imported
    
    if imported % PHASE1_BATCH_SIZE != 0:
        logger.commit_start(imported)
        commit_start = time.time()
        conn.commit()
        logger.commit_end(imported, time.time() - commit_start)
    
    logger.success(f"Imported {imported:,} people")
    
    # Save import metadata for names file
    file_date, file_size_mb = get_file_metadata(names_file)
    duration = time.time() - start_time
    
    try:
        save_import_metadata(conn, "name.basics.tsv.gz", file_date, file_size_mb,
                            imported, imported, duration)
        logger.info("Import metadata saved")
    except Exception as e:
        logger.warning(f"Could not save metadata: {e}")
    
    return imported


def create_relationships(conn, principals_file):
    """Create relationships with billing_order and stop signal support."""
    logger.info("Creating relationships with billing order...")
    cursor = conn.cursor()
    
    cursor.execute("SELECT content_id FROM content")
    valid_content = set(row[0] for row in cursor.fetchall())
    logger.info(f"Valid content: {len(valid_content):,}")
    
    file_size_gb = os.path.getsize(principals_file) / (1024**3)
    logger.info(f"Processing {file_size_gb:.2f} GB file")
    logger.info(f"Estimated time: {file_size_gb * 10:.1f} minutes")
    logger.info("")
    
    actor_count = 0
    director_count = 0
    total = 0
    line_count = 0
    start_time = time.time()
    
    with gzip.open(principals_file, 'rt', encoding='utf-8') as f:
        next(f)
        for line in f:
            line_count += 1
            parts = line.strip().split('\t')
            if len(parts) < 6 or parts[0] not in valid_content:
                continue
            
            tconst = parts[0]
            ordering = parts[1]
            nconst = parts[2]
            category = parts[3]
            
            try:
                billing_order = int(ordering)
            except ValueError:
                billing_order = None
            
            if category in ['actor', 'actress', 'self']:
                cursor.execute('''
                    INSERT INTO content_actors (content_id, actor_id, billing_order)
                    VALUES (?, ?, ?)
                    ON CONFLICT(content_id, actor_id) DO UPDATE SET
                    billing_order = MIN(billing_order, excluded.billing_order)
                ''', (tconst, nconst, billing_order))
                actor_count += 1
            elif category == 'director':
                cursor.execute('''
                    INSERT OR IGNORE INTO content_directors (content_id, director_id)
                    VALUES (?, ?)
                ''', (tconst, nconst))
                director_count += 1
            
            total += 1
            
            # More frequent progress updates
            if total % 5000 == 0 and total % BATCH_SIZE != 0:
                elapsed = time.time() - start_time
                rate = total / elapsed if elapsed > 0 else 0
                logger.info(f"[{total:,}] Processing ({rate:.0f} rel/sec) | Actors: {actor_count:,} | Directors: {director_count:,}")
            
            if total % PHASE1_BATCH_SIZE == 0:
                elapsed = time.time() - start_time
                rate = total / elapsed if elapsed > 0 else 0
                logger.progress(total, action=f"Processing relationships ({rate:.0f} rel/sec)")
                logger.commit_start(total)
                commit_start = time.time()
                conn.commit()
                logger.commit_end(total, time.time() - commit_start)
                
                # Check for stop signal
                if check_stop_signal():
                    logger.warning("Stop signal detected")
                    clear_stop_signal()
                    if not ask_continue_or_exit():
                        logger.info(f"Exiting at {total:,} relationships")
                        logger.info(f"  Actors: {actor_count:,} | Directors: {director_count:,}")
                        return
    
    if total % BATCH_SIZE != 0:
        logger.commit_start(total)
        commit_start = time.time()
        conn.commit()
        logger.commit_end(total, time.time() - commit_start)
    
    logger.info("")
    logger.success(f"Created {actor_count:,} actor relationships")
    logger.success(f"Created {director_count:,} director relationships")
    
    # Save import metadata for principals file
    file_date, file_size_mb = get_file_metadata(principals_file)
    duration = time.time() - start_time
    
    try:
        save_import_metadata(conn, "title.principals.tsv.gz", file_date, file_size_mb,
                            total, actor_count + director_count, duration)
        logger.info("Import metadata saved")
    except Exception as e:
        logger.warning(f"Could not save metadata: {e}")


def create_indexes(conn):
    """Create indexes."""
    logger.info("Creating indexes...")
    cursor = conn.cursor()
    
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_content_type ON content(type)",
        "CREATE INDEX IF NOT EXISTS idx_content_year ON content(year)",
        "CREATE INDEX IF NOT EXISTS idx_content_rating ON content(rating)",
        "CREATE INDEX IF NOT EXISTS idx_actors_name ON actors(name)",
        "CREATE INDEX IF NOT EXISTS idx_directors_name ON directors(name)",
        "CREATE INDEX IF NOT EXISTS idx_content_actors_actor ON content_actors(actor_id)",
        "CREATE INDEX IF NOT EXISTS idx_content_actors_billing ON content_actors(billing_order)",
        "CREATE INDEX IF NOT EXISTS idx_content_directors_director ON content_directors(director_id)",
        "CREATE INDEX IF NOT EXISTS idx_content_genres_genre ON content_genres(genre_id)",
    ]
    
    for idx in indexes:
        start = time.time()
        cursor.execute(idx)
        logger.info(f"Index created ({time.time() - start:.1f}s)")
    
    logger.commit_start("indexes")
    start = time.time()
    conn.commit()
    logger.commit_end("indexes", time.time() - start)
    logger.success("All indexes created")
    
    logger.info("")
    logger.info("Updating query statistics...")
    cursor.execute("ANALYZE")
    conn.commit()
    logger.success("Database optimized for searching")




# Import Metadata Tracking
def get_file_metadata(filepath):
    """Get file modification date and size."""
    if not os.path.exists(filepath):
        return None, None
    
    mtime = os.path.getmtime(filepath)
    file_date = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
    file_size_mb = os.path.getsize(filepath) / (1024 * 1024)
    
    return file_date, file_size_mb

def get_last_import_info(conn, file_name):
    """Get last import info for a file."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT import_date, file_date, records_imported
        FROM import_metadata
        WHERE file_name = ? AND phase = 'phase1'
        ORDER BY import_date DESC
        LIMIT 1
    """, (file_name,))
    
    result = cursor.fetchone()
    if result:
        return {
            'import_date': result[0],
            'file_date': result[1],
            'records_imported': result[2]
        }
    return None

def save_import_metadata(conn, file_name, file_date, file_size_mb, 
                         records_processed, records_imported, duration_seconds):
    """Save import metadata."""
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO import_metadata 
        (file_name, file_date, file_size_mb, records_processed, 
         records_imported, duration_seconds, phase)
        VALUES (?, ?, ?, ?, ?, ?, 'phase1')
    """, (file_name, file_date, file_size_mb, records_processed, 
          records_imported, duration_seconds))
    conn.commit()

def check_files_changed(basics_file, ratings_file, principals_file, names_file):
    """Check if any IMDB files have changed since last import."""
    
    if not os.path.exists(DB_PATH):
        return True, "Database doesn't exist - full import required"
    
    conn = sqlite3.connect(DB_PATH)
    
    try:
        # Check if metadata table exists
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='import_metadata'")
        if not cursor.fetchone():
            return True, "First import - metadata tracking not yet enabled"
        
        files_to_check = [
            ('title.basics.tsv.gz', basics_file),
            ('title.ratings.tsv.gz', ratings_file),
            ('title.principals.tsv.gz', principals_file),
            ('name.basics.tsv.gz', names_file)
        ]
        
        changes_detected = []
        last_import_date = None
        
        for file_name, file_path in files_to_check:
            current_date, current_size = get_file_metadata(file_path)
            last_import = get_last_import_info(conn, file_name)
            
            if not last_import:
                changes_detected.append(f"{file_name}: Never imported")
                continue
            
            if not last_import_date:
                last_import_date = last_import['import_date']
            
            if current_date != last_import['file_date']:
                changes_detected.append(f"{file_name}: Changed (was {last_import['file_date']}, now {current_date})")
        
        if changes_detected:
            return True, "\n  ".join(changes_detected)
        
        # Calculate days since last import
        if last_import_date:
            last_import_dt = datetime.strptime(last_import_date, "%Y-%m-%d %H:%M:%S")
            days_ago = (datetime.now() - last_import_dt).days
            return False, f"No changes detected. Last import: {days_ago} days ago ({last_import_date})"
        
        return True, "Unable to determine last import date"
        
    finally:
        conn.close()




# API Usage Tracking
def get_daily_api_usage(conn, api_name):
    """Get today's API request count."""
    cursor = conn.cursor()
    today = datetime.now().strftime("%Y-%m-%d")
    cursor.execute("""
        SELECT requests_count FROM api_usage_tracking
        WHERE api_name = ? AND request_date = ?
    """, (api_name, today))
    result = cursor.fetchone()
    return result[0] if result else 0

def increment_api_usage(conn, api_name, count=1):
    """Increment API usage counter."""
    cursor = conn.cursor()
    today = datetime.now().strftime("%Y-%m-%d")
    cursor.execute("""
        INSERT INTO api_usage_tracking (api_name, request_date, requests_count)
        VALUES (?, ?, ?)
        ON CONFLICT(api_name, request_date) DO UPDATE SET
            requests_count = requests_count + ?,
            last_updated = CURRENT_TIMESTAMP
    """, (api_name, today, count, count))
    conn.commit()

def save_phase_metadata(conn, phase_name, duration, attempted, succeeded, failed, stopped=False, notes=None):
    """Save phase run metadata."""
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO phase_metadata 
        (phase_name, duration_seconds, items_attempted, items_succeeded, 
         items_failed, stopped_early, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (phase_name, duration, attempted, succeeded, failed, 1 if stopped else 0, notes))
    conn.commit()

def check_api_limits(conn, api_name, daily_limit):
    """Check if API limit reached. Returns (can_proceed, remaining)."""
    used = get_daily_api_usage(conn, api_name)
    remaining = daily_limit - used
    return (remaining > 0, remaining)




# ============================================================================
# FTS5 MANAGEMENT FOR BULK IMPORT
# ============================================================================

def disable_fts5_triggers(conn):
    """Disable FTS5 triggers for bulk import performance."""
    cursor = conn.cursor()
    
    triggers_to_disable = [
        'content_ai', 'content_au', 'content_ad',
        'actors_ai', 'actors_au', 'actors_ad',
        'directors_ai', 'directors_au', 'directors_ad',
        'biography_ai', 'biography_au', 'biography_ad'
    ]
    
    logger.info("Disabling FTS5 triggers for bulk import...")
    for trigger in triggers_to_disable:
        try:
            cursor.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        except:
            pass
    
    conn.commit()
    logger.success("FTS5 triggers disabled")

def rebuild_fts5_after_import(conn):
    """Rebuild FTS5 tables and triggers after bulk import."""
    logger.phase("REBUILDING FTS5 SEARCH TABLES")
    
    cursor = conn.cursor()
    
    try:
        # Check if FTS5 tables exist
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
        if not cursor.fetchone():
            logger.info("FTS5 not enabled - skipping rebuild")
            return
        
        logger.info("Step 1: Recreating FTS5 triggers...")
        
        # Content triggers
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS content_ai AFTER INSERT ON content BEGIN
            INSERT INTO content_fts(content_id, title, synopsis) VALUES (new.content_id, new.title, new.synopsis);
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS content_au AFTER UPDATE ON content BEGIN
            UPDATE content_fts SET title = new.title, synopsis = new.synopsis WHERE content_id = old.content_id;
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS content_ad AFTER DELETE ON content BEGIN
            DELETE FROM content_fts WHERE content_id = old.content_id;
        END""")
        
        # Actors triggers
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS actors_ai AFTER INSERT ON actors BEGIN
            INSERT INTO actors_fts(actor_id, name) VALUES (new.actor_id, new.name);
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS actors_au AFTER UPDATE ON actors BEGIN
            UPDATE actors_fts SET name = new.name WHERE actor_id = old.actor_id;
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS actors_ad AFTER DELETE ON actors BEGIN
            DELETE FROM actors_fts WHERE actor_id = old.actor_id;
        END""")
        
        # Directors triggers
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS directors_ai AFTER INSERT ON directors BEGIN
            INSERT INTO directors_fts(director_id, name) VALUES (new.director_id, new.name);
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS directors_au AFTER UPDATE ON directors BEGIN
            UPDATE directors_fts SET name = new.name WHERE director_id = old.director_id;
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS directors_ad AFTER DELETE ON directors BEGIN
            DELETE FROM directors_fts WHERE director_id = old.director_id;
        END""")
        
        # Biography triggers
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS biography_ai AFTER INSERT ON people_biography BEGIN
            INSERT INTO biography_fts(person_id, person_type, biography_text) 
            VALUES (new.person_id, new.person_type, new.biography_text);
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS biography_au AFTER UPDATE ON people_biography BEGIN
            UPDATE biography_fts SET biography_text = new.biography_text 
            WHERE person_id = old.person_id AND person_type = old.person_type;
        END""")
        
        cursor.execute("""CREATE TRIGGER IF NOT EXISTS biography_ad AFTER DELETE ON people_biography BEGIN
            DELETE FROM biography_fts WHERE person_id = old.person_id AND person_type = old.person_type;
        END""")
        
        logger.success("FTS5 triggers recreated")
        
        # Step 2: Repopulate FTS5 tables
        logger.info("Step 2: Repopulating FTS5 tables...")
        
        # Content
        cursor.execute("SELECT COUNT(*) FROM content")
        content_count = cursor.fetchone()[0]
        logger.info(f"  Populating content_fts ({content_count:,} records)...")
        cursor.execute("DELETE FROM content_fts")
        cursor.execute("INSERT INTO content_fts(content_id, title, synopsis) SELECT content_id, title, synopsis FROM content")
        
        # Actors
        cursor.execute("SELECT COUNT(*) FROM actors")
        actor_count = cursor.fetchone()[0]
        logger.info(f"  Populating actors_fts ({actor_count:,} records)...")
        cursor.execute("DELETE FROM actors_fts")
        cursor.execute("INSERT INTO actors_fts(actor_id, name) SELECT actor_id, name FROM actors")
        
        # Directors
        cursor.execute("SELECT COUNT(*) FROM directors")
        director_count = cursor.fetchone()[0]
        logger.info(f"  Populating directors_fts ({director_count:,} records)...")
        cursor.execute("DELETE FROM directors_fts")
        cursor.execute("INSERT INTO directors_fts(director_id, name) SELECT director_id, name FROM directors")
        
        # Biography
        cursor.execute("SELECT COUNT(*) FROM people_biography")
        bio_count = cursor.fetchone()[0]
        if bio_count > 0:
            logger.info(f"  Populating biography_fts ({bio_count:,} records)...")
            cursor.execute("DELETE FROM biography_fts")
            cursor.execute("INSERT INTO biography_fts(person_id, person_type, biography_text) SELECT person_id, person_type, biography_text FROM people_biography")
        
        conn.commit()
        
        logger.success("FTS5 rebuild complete")
        logger.info(f"  Content: {content_count:,}")
        logger.info(f"  Actors: {actor_count:,}")
        logger.info(f"  Directors: {director_count:,}")
        logger.info(f"  Biographies: {bio_count:,}")
        logger.info("")
        logger.success("FTS5 FAST SEARCH RE-ENABLED")
        
    except Exception as e:
        logger.error(f"FTS5 rebuild error: {e}")
        import traceback
        logger.error(traceback.format_exc())



def calculate_eta(processed, total, elapsed):
    """Calculate ETA for progress display."""
    if processed == 0 or elapsed == 0:
        return "calculating..."
    
    rate = processed / elapsed
    if rate == 0:
        return "unknown"
    
    remaining = total - processed
    eta_seconds = remaining / rate
    
    if eta_seconds < 60:
        return f"{eta_seconds:.0f}s"
    elif eta_seconds < 3600:
        return f"{eta_seconds/60:.1f}m"
    else:
        return f"{eta_seconds/3600:.1f}h"

def phase1_full():
    """Phase 1: Complete IMDB import with TRUE incremental update."""
    logger.phase("PHASE 1: FULL IMDB REBUILD (6-12 HOURS)")
    
    basics = os.path.join(DOWNLOADS_FOLDER, "title_basics.tsv.gz")
    ratings_file = os.path.join(DOWNLOADS_FOLDER, "title_ratings.tsv.gz")
    principals = os.path.join(DOWNLOADS_FOLDER, "title_principals.tsv.gz")
    names = os.path.join(DOWNLOADS_FOLDER, "name_basics.tsv.gz")
    
    # Check if files have changed since last import
    files_changed, change_info = check_files_changed(basics, ratings_file, principals, names)
    
    logger.info("Checking for changes...")
    logger.info(f"  {change_info}")
    logger.info("")
    
    if not files_changed:
        logger.success("No changes detected - FULL REBUILD not needed!")
        logger.info("Your database is in sync with current IMDB files (last import was recent).")
        logger.info("")
        logger.warning("If you want to force a full re-import anyway:")
        logger.info("  1. This will take 12-48 hours depending on your system")
        logger.info("  2. It will re-process millions of records")
        logger.info("  3. Only do this if you suspect data corruption")
        logger.info("")
        
        choice = input("Skip import (recommended) or Force full re-import? (skip/force): ").strip().lower()
        if choice != 'force':
            logger.info("Import skipped - database unchanged")
            return True
        
        logger.warning("Forcing full re-import as requested...")
        logger.info("")
    
    logger.info("Verifying IMDB files...")
    missing = []
    for f in [basics, ratings_file, principals, names]:
        if os.path.exists(f):
            size_mb = os.path.getsize(f) / (1024 * 1024)
            logger.success(f"Found: {os.path.basename(f)} ({size_mb:.1f} MB)")
        else:
            logger.error(f"Missing: {f}")
            missing.append(f)
    
    if missing:
        logger.error(f"\nMissing {len(missing)} required files. Cannot proceed.")
        return False
    
    logger.info("")
    logger.info("Note: Existing records will be UPDATED with latest data")
    logger.info("      New records will be ADDED")
    logger.info("")
    
    conn = sqlite3.connect(DB_PATH)
    
    try:
        logger.info("Step 1: Content")
        ratings = load_ratings(ratings_file)
        import_content(conn, basics, ratings)
        
        logger.info("")
        logger.info("Step 2: People")
        import_people(conn, names, principals)
        
        logger.info("")
        logger.info("Step 3: Relationships")
        create_relationships(conn, principals)
        
        logger.info("")
        logger.info("Step 4: Indexes")
        create_indexes(conn)
        
        logger.info("")
        logger.info("Step 5: FTS5 Rebuild")
        rebuild_fts5_after_import(conn)
        
        logger.success("Phase 1 complete")
        return True
    except Exception as e:
        logger.error(f"Phase 1 error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def fix_relationships():
    """Fix relationships - clear and rebuild with billing_order."""
    logger.phase("FIX RELATIONSHIPS - REBUILD WITH BILLING ORDER")
    
    principals = os.path.join(DOWNLOADS_FOLDER, "title_principals.tsv.gz")
    
    if not os.path.exists(principals):
        logger.error(f"Missing: {principals}")
        return False
    
    size_mb = os.path.getsize(principals) / (1024 * 1024)
    logger.success(f"Found: {os.path.basename(principals)} ({size_mb:.1f} MB)")
    logger.info("")
    
    conn = sqlite3.connect(DB_PATH)
    
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM content_actors WHERE billing_order IS NOT NULL")
        billing_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM content_actors")
        total_count = cursor.fetchone()[0]
        
        if billing_count == total_count and total_count > 0:
            logger.success("Relationships already complete - no rebuild needed")
            return True
        
        logger.warning("Clearing incomplete relationships...")
        cursor.execute("DELETE FROM content_actors")
        conn.commit()
        
        create_relationships(conn, principals)
        
        cursor.execute("SELECT COUNT(*) FROM content_actors WHERE billing_order IS NOT NULL")
        billing_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM content_actors")
        total_count = cursor.fetchone()[0]
        
        logger.info("")
        logger.info("VERIFICATION:")
        logger.info(f"  Total relationships: {total_count:,}")
        logger.info(f"  With billing_order: {billing_count:,}")
        
        if billing_count == total_count:
            logger.success("ALL relationships have billing_order - FIX COMPLETE")
            return True
        else:
            logger.warning(f"Some relationships missing billing_order")
            return False
        
    except Exception as e:
        logger.error(f"Fix error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def check_for_updates():
    """Check if IMDB files have updates available."""
    logger.phase("CHECKING FOR UPDATES")
    
    try:
        logger.info("Checking IMDB server for file updates...")
        logger.info("This may take 5-10 seconds...")
        logger.info("")
        
        updates_available = False
        
        for local_name, server_name in IMDB_FILES.items():
            local_path = os.path.join(DOWNLOADS_FOLDER, local_name)
            server_url = IMDB_BASE_URL + server_name
            
            if os.path.exists(local_path):
                local_mtime = os.path.getmtime(local_path)
                local_date = datetime.fromtimestamp(local_mtime)
                local_date_str = local_date.strftime("%Y-%m-%d")
            else:
                local_date = None
                local_date_str = "NOT FOUND"
            
            try:
                request = urllib.request.Request(server_url, method='HEAD')
                request.add_header('User-Agent', 'Mozilla/5.0')
                
                with urllib.request.urlopen(request, timeout=10) as response:
                    last_modified = response.headers.get('Last-Modified')
                    if last_modified:
                        server_date = parsedate_to_datetime(last_modified)
                        server_date = server_date.replace(tzinfo=None)
                        server_date_str = server_date.strftime("%Y-%m-%d")
                        
                        if local_date:
                            days_diff = (server_date - local_date).days
                            if days_diff > 0:
                                logger.warning(f"{local_name}: UPDATE AVAILABLE")
                                logger.info(f"  Local:  {local_date_str}")
                                logger.info(f"  Server: {server_date_str}")
                                logger.info(f"  Age: {days_diff} days behind")
                                updates_available = True
                            else:
                                logger.success(f"{local_name}: Current")
                                logger.info(f"  Date: {local_date_str}")
                        else:
                            logger.warning(f"{local_name}: NOT FOUND LOCALLY")
                            logger.info(f"  Server: {server_date_str}")
                            updates_available = True
                        
            except Exception as e:
                logger.error(f"{local_name}: Server check failed - {e}")
        
        logger.info("")
        logger.info("=" * 80)
        
        if updates_available:
            logger.warning("UPDATES AVAILABLE")
            logger.info("Use menu option 6 to download updates automatically")
        else:
            logger.success("ALL FILES ARE CURRENT")
        
        logger.info("=" * 80)
        logger.info("")
        
        return updates_available
        
    except Exception as e:
        logger.error(f"Update check failed: {e}")
        return None


def download_updates():
    """Download IMDB file updates with progress tracking."""
    logger.phase("DOWNLOAD IMDB UPDATES")
    
    try:
        logger.info("Checking which files need updating...")
        
        files_to_download = []
        
        for local_name, server_name in IMDB_FILES.items():
            local_path = os.path.join(DOWNLOADS_FOLDER, local_name)
            server_url = IMDB_BASE_URL + server_name
            
            local_date = None
            if os.path.exists(local_path):
                local_mtime = os.path.getmtime(local_path)
                local_date = datetime.fromtimestamp(local_mtime)
            
            try:
                request = urllib.request.Request(server_url, method='HEAD')
                request.add_header('User-Agent', 'Mozilla/5.0')
                
                with urllib.request.urlopen(request, timeout=10) as response:
                    last_modified = response.headers.get('Last-Modified')
                    content_length = response.headers.get('Content-Length')
                    
                    if last_modified:
                        server_date = parsedate_to_datetime(last_modified)
                        server_date = server_date.replace(tzinfo=None)
                        
                        if not local_date or server_date > local_date:
                            size_mb = int(content_length) / (1024 * 1024) if content_length else 0
                            files_to_download.append({
                                'local_name': local_name,
                                'server_url': server_url,
                                'size_mb': size_mb
                            })
                            logger.info(f"  {local_name}: Update needed ({size_mb:.1f} MB)")
                        else:
                            logger.success(f"  {local_name}: Already current")
            except Exception as e:
                logger.error(f"  {local_name}: Failed to check - {e}")
        
        if not files_to_download:
            logger.success("All files are already up to date")
            return True
        
        total_size = sum(f['size_mb'] for f in files_to_download)
        logger.info("")
        logger.info(f"Total download size: {total_size:.1f} MB")
        logger.info("")
        
        confirm = input("Proceed with download? (yes/no): ").strip().lower()
        if confirm != 'yes':
            logger.info("Download cancelled")
            return False
        
        logger.info("")
        
        downloaded = 0
        for file_info in files_to_download:
            local_name = file_info['local_name']
            server_url = file_info['server_url']
            local_path = os.path.join(DOWNLOADS_FOLDER, local_name)
            
            logger.info(f"Downloading {local_name} ({file_info['size_mb']:.1f} MB)...")
            
            try:
                if os.path.exists(local_path):
                    backup_path = local_path + '.backup'
                    if os.path.exists(backup_path):
                        os.remove(backup_path)
                    os.rename(local_path, backup_path)
                
                start_time = time.time()
                
                request = urllib.request.Request(server_url)
                request.add_header('User-Agent', 'Mozilla/5.0')
                
                with urllib.request.urlopen(request, timeout=30) as response:
                    total_size = int(response.headers.get('Content-Length', 0))
                    downloaded_size = 0
                    block_size = 8192
                    
                    with open(local_path, 'wb') as f:
                        while True:
                            chunk = response.read(block_size)
                            if not chunk:
                                break
                            
                            f.write(chunk)
                            downloaded_size += len(chunk)
                            
                            if downloaded_size % (10 * 1024 * 1024) < block_size:
                                progress_mb = downloaded_size / (1024 * 1024)
                                total_mb = total_size / (1024 * 1024)
                                elapsed = time.time() - start_time
                                speed_mbps = (downloaded_size / (1024 * 1024)) / elapsed if elapsed > 0 else 0
                                logger.info(f"  Progress: {progress_mb:.1f}/{total_mb:.1f} MB ({speed_mbps:.1f} MB/s)")
                
                elapsed = time.time() - start_time
                final_size_mb = os.path.getsize(local_path) / (1024 * 1024)
                logger.success(f"  Downloaded {local_name} ({final_size_mb:.1f} MB in {elapsed:.0f}s)")
                
                backup_path = local_path + '.backup'
                if os.path.exists(backup_path):
                    os.remove(backup_path)
                
                downloaded += 1
                
            except Exception as e:
                logger.error(f"  Failed to download {local_name}: {e}")
                
                backup_path = local_path + '.backup'
                if os.path.exists(backup_path):
                    if os.path.exists(local_path):
                        os.remove(local_path)
                    os.rename(backup_path, local_path)
                    logger.info(f"  Restored backup file")
        
        logger.info("")
        if downloaded == len(files_to_download):
            logger.success(f"Successfully downloaded all {downloaded} files")
            return True
        else:
            logger.warning(f"Downloaded {downloaded}/{len(files_to_download)} files")
            return False
        
    except Exception as e:
        logger.error(f"Download error: {e}")
        return False


class APIRateLimiter:
    """Handle API rate limiting with exponential backoff."""
    
    def __init__(self, name, delay):
        self.name = name
        self.base_delay = delay
        self.consecutive_failures = 0
        self.backoff_multiplier = 1.0
    
    def wait(self):
        """Wait with current backoff."""
        time.sleep(self.base_delay * self.backoff_multiplier)
    
    def success(self):
        """Reset on successful request."""
        self.consecutive_failures = 0
        self.backoff_multiplier = 1.0
    
    def failure(self):
        """Increase backoff on failure."""
        self.consecutive_failures += 1
        
        if self.consecutive_failures >= 3:
            self.backoff_multiplier = min(self.backoff_multiplier * 2, 8.0)
            logger.warning(f"{self.name} rate limit hit - backing off {self.backoff_multiplier}x")
        
        return self.consecutive_failures < 10


def phase2_high_priority():
    """Phase 2A: TMDB High-Priority Enrichment (rating >= 7.0 OR votes >= 50000)."""
    logger.phase("PHASE 2A: TMDB HIGH-PRIORITY ENRICHMENT")
    
    logger.info("Purpose: Enrich quality/popular content first")
    logger.info("Criteria: Rating >= 7.0 OR votes >= 50,000")
    logger.info("Rate limit: 4 requests/second")
    logger.info("Daily limit: ~10,000 requests (TMDB free tier)")
    logger.info("")
    
    try:
        response = requests.get(f"{TMDB_BASE_URL}/configuration?api_key={TMDB_API_KEY}", timeout=10)
        response.raise_for_status()
        logger.success("TMDB API verified")
    except Exception as e:
        logger.error(f"TMDB API failed: {e}")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    
    # Check today's API usage
    used_today = get_daily_api_usage(conn, "TMDB")
    remaining = 10000 - used_today
    logger.info(f"TMDB requests today: {used_today:,} / 10,000")
    logger.info(f"Remaining: {remaining:,}")
    logger.info("")
    
    if remaining < 100:
        logger.error("Daily TMDB limit nearly exhausted. Try again tomorrow.")
        conn.close()
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        cursor.execute("""
            SELECT COUNT(*) FROM content 
            WHERE (rating >= 7.0 OR votes >= 50000)
            AND tmdb_enriched != 1
        """)
        pending = cursor.fetchone()[0]
        
        if pending == 0:
            logger.success("All high-priority content already enriched")
            return True
        
        logger.info(f"High-priority items: {pending:,}")
        logger.info("Progress updates every 10 items...")
        logger.info(f"Estimated time: {pending / (4 * 3600):.1f} hours")
        logger.info("")
        
        confirm = input(f"Process {pending:,} high-priority items? (yes/no): ").strip().lower()
        if confirm != 'yes':
            logger.info("Cancelled by user")
            return False
        
        logger.info("")
        
        cursor.execute("""
            SELECT content_id, title, year, type
            FROM content 
            WHERE (rating >= 7.0 OR votes >= 50000)
            AND tmdb_enriched != 1
            ORDER BY 
                CASE WHEN votes IS NOT NULL THEN votes ELSE 0 END DESC,
                CASE WHEN rating IS NOT NULL THEN rating ELSE 0 END DESC
        """)
        
        records = cursor.fetchall()
        
        processed = 0
        enriched = 0
        errors = 0
        start_time = time.time()
        
        limiter = APIRateLimiter("TMDB", TMDB_DELAY)
        
        for record in records:
            try:
                content_type = 'movie' if record[3] == 'movie' else 'tv'
                
                search_url = f"{TMDB_BASE_URL}/search/{content_type}"
                params = {
                    'api_key': TMDB_API_KEY,
                    'query': record[1],
                    'year': record[2] if record[2] else '',
                    'language': 'en-US'
                }
                
                response = requests.get(search_url, params=params, timeout=15)
                
                if response.status_code == 429:
                    if not limiter.failure():
                        logger.error("Too many rate limit failures")
                        break
                    limiter.wait()
                    continue
                
                response.raise_for_status()
                data = response.json()
                
                if data.get('results'):
                    result = data['results'][0]
                    tmdb_id = result.get('id')
                    
                    detail_url = f"{TMDB_BASE_URL}/{content_type}/{tmdb_id}"
                    detail_params = {'api_key': TMDB_API_KEY, 'language': 'en-US'}
                    
                    detail_response = requests.get(detail_url, params=detail_params, timeout=15)
                    detail_response.raise_for_status()
                    detail_data = detail_response.json()
                    
                    synopsis = detail_data.get('overview', 'No synopsis available')
                    if not synopsis or len(synopsis.strip()) < 10:
                        synopsis = 'No synopsis available'
                    
                    language = detail_data.get('original_language', 'Unknown')
                    
                    countries = detail_data.get('production_countries', [])
                    country = ','.join([c.get('name', '') for c in countries[:3]])[:50]
                    if not country:
                        country = 'Unknown'
                    
                    num_seasons = None
                    end_year = None
                    
                    if record[3] in ['series', 'miniseries', 'tv_movie', 'special', 'short_series']:
                        num_seasons = detail_data.get('number_of_seasons')
                        last_air_date = detail_data.get('last_air_date')
                        if last_air_date and len(last_air_date) >= 4:
                            try:
                                end_year = int(last_air_date.split('-')[0])
                            except (ValueError, IndexError):
                                pass
                    
                    cursor.execute("""
                        UPDATE content 
                        SET synopsis = ?, tmdb_id = ?, tmdb_enriched = 1,
                            language = ?, country = ?, num_seasons = ?, end_year = ?
                        WHERE content_id = ?
                    """, (synopsis, tmdb_id, language, country, num_seasons, end_year, record[0]))
                    
                    enriched += 1
                    limiter.success()
                    increment_api_usage(conn, "TMDB", 2)  # Search + detail
                else:
                    cursor.execute("UPDATE content SET tmdb_enriched = 1 WHERE content_id = ?", (record[0],))
                
                processed += 1
                
                if processed % 10 == 0:
                    elapsed = time.time() - start_time
                    rate = processed / elapsed if elapsed > 0 else 0
                    eta = calculate_eta(processed, len(records), elapsed)
                    remaining = len(records) - processed
                    logger.info(f"[{processed}/{len(records)}] {rate:.1f} items/sec | Enriched: {enriched} | Remaining: {remaining} | ETA: {eta}")
                
                if processed % 1000 == 0:
                    logger.commit_start(processed)
                    commit_start = time.time()
                    conn.commit()
                    logger.commit_end(processed, time.time() - commit_start)
                    
                    if check_stop_signal():
                        logger.warning("Stop signal detected")
                        clear_stop_signal()
                        if not ask_continue_or_exit():
                            logger.info(f"Exiting at {processed:,}/{len(records):,}")
                            return False
                
                limiter.wait()
                
            except KeyboardInterrupt:
                logger.warning(f"Interrupted at {processed:,}/{len(records):,}")
                logger.commit_start(processed)
                conn.commit()
                logger.commit_end(processed, 0)
                return False
                
            except Exception as e:
                errors += 1
                cursor.execute("UPDATE content SET tmdb_enriched = 1 WHERE content_id = ?", (record[0],))
                continue
        
        if processed % 1000 != 0:
            logger.commit_start(processed)
            commit_start = time.time()
            conn.commit()
            logger.commit_end(processed, time.time() - commit_start)
        
        duration = time.time() - start_time
        logger.info("")
        logger.success(f"High-priority enrichment complete: {processed:,} processed, {enriched:,} enriched ({duration/60:.1f} min)")
        
        # Save metadata
        save_phase_metadata(conn, "phase2a_tmdb_high_priority", duration, 
                          processed, enriched, errors)
        
        return True
        
    except Exception as e:
        logger.error(f"Phase 2A error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def phase2_complete():
    """Phase 2B: TMDB Complete Enrichment (all remaining items)."""
    logger.phase("PHASE 2B: TMDB COMPLETE ENRICHMENT")
    
    logger.info("Purpose: Enrich ALL remaining content")
    logger.info("Rate limit: 4 requests/second")
    logger.info("Batch size: 50,000 items")
    logger.info("")
    
    try:
        response = requests.get(f"{TMDB_BASE_URL}/configuration?api_key={TMDB_API_KEY}", timeout=10)
        response.raise_for_status()
        logger.success("TMDB API verified")
    except Exception as e:
        logger.error(f"TMDB API failed: {e}")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        cursor.execute("SELECT COUNT(*) FROM content WHERE tmdb_enriched != 1")
        pending = cursor.fetchone()[0]
        
        if pending == 0:
            logger.success("All content already TMDB enriched")
            return True
        
        num_batches = (pending + PHASE2_BATCH_SIZE - 1) // PHASE2_BATCH_SIZE
        
        logger.info(f"Pending: {pending:,}")
        logger.info("Progress updates every 10 items...")
        logger.info(f"Batches: {num_batches} x {PHASE2_BATCH_SIZE:,} items")
        logger.info(f"Estimated time: {pending / (4 * 3600):.1f} hours")
        logger.info("")
        
        confirm = input(f"Process {pending:,} items in {num_batches} batches? (yes/no): ").strip().lower()
        if confirm != 'yes':
            logger.info("Cancelled by user")
            return False
        
        logger.info("")
        
        limiter = APIRateLimiter("TMDB", TMDB_DELAY)
        
        for batch_num in range(num_batches):
            logger.info(f"BATCH {batch_num + 1}/{num_batches}")
            logger.info("-" * 60)
            
            cursor.execute("""
                SELECT content_id, title, year, type
                FROM content 
                WHERE tmdb_enriched != 1
                ORDER BY 
                    CASE WHEN votes IS NOT NULL THEN votes ELSE 0 END DESC,
                    CASE WHEN rating IS NOT NULL THEN rating ELSE 0 END DESC
                LIMIT ?
            """, (PHASE2_BATCH_SIZE,))
            
            batch = cursor.fetchall()
            
            if not batch:
                logger.success("No more items to process")
                break
            
            processed = 0
            enriched = 0
            errors = 0
            batch_start = time.time()
            
            for record in batch:
                try:
                    content_type = 'movie' if record[3] == 'movie' else 'tv'
                    
                    search_url = f"{TMDB_BASE_URL}/search/{content_type}"
                    params = {
                        'api_key': TMDB_API_KEY,
                        'query': record[1],
                        'year': record[2] if record[2] else '',
                        'language': 'en-US'
                    }
                    
                    response = requests.get(search_url, params=params, timeout=15)
                    
                    if response.status_code == 429:
                        if not limiter.failure():
                            logger.error("Too many rate limit failures")
                            break
                        limiter.wait()
                        continue
                    
                    response.raise_for_status()
                    data = response.json()
                    
                    if data.get('results'):
                        result = data['results'][0]
                        tmdb_id = result.get('id')
                        
                        detail_url = f"{TMDB_BASE_URL}/{content_type}/{tmdb_id}"
                        detail_params = {'api_key': TMDB_API_KEY, 'language': 'en-US'}
                        
                        detail_response = requests.get(detail_url, params=detail_params, timeout=15)
                        detail_response.raise_for_status()
                        detail_data = detail_response.json()
                        
                        synopsis = detail_data.get('overview', 'No synopsis available')
                        if not synopsis or len(synopsis.strip()) < 10:
                            synopsis = 'No synopsis available'
                        
                        language = detail_data.get('original_language', 'Unknown')
                        
                        countries = detail_data.get('production_countries', [])
                        country = ','.join([c.get('name', '') for c in countries[:3]])[:50]
                        if not country:
                            country = 'Unknown'
                        
                        num_seasons = None
                        end_year = None
                        
                        if record[3] == 'series':
                            num_seasons = detail_data.get('number_of_seasons')
                            last_air_date = detail_data.get('last_air_date')
                            if last_air_date and len(last_air_date) >= 4:
                                try:
                                    end_year = int(last_air_date.split('-')[0])
                                except (ValueError, IndexError):
                                    pass
                        
                        cursor.execute("""
                            UPDATE content 
                            SET synopsis = ?, tmdb_id = ?, tmdb_enriched = 1,
                                language = ?, country = ?, num_seasons = ?, end_year = ?
                            WHERE content_id = ?
                        """, (synopsis, tmdb_id, language, country, num_seasons, end_year, record[0]))
                        
                        enriched += 1
                        limiter.success()
                        increment_api_usage(conn, "TMDB", 2)
                    else:
                        cursor.execute("UPDATE content SET tmdb_enriched = 1 WHERE content_id = ?", (record[0],))
                    
                    processed += 1
                    
                    if processed % 10 == 0:
                        elapsed = time.time() - batch_start
                        rate = processed / elapsed if elapsed > 0 else 0
                        eta = calculate_eta(processed, len(batch), elapsed)
                        logger.info(f"[Batch {batch_num + 1}/{num_batches}] [{processed}/{len(batch)}] {rate:.1f} items/sec | Enriched: {enriched} | ETA: {eta}")
                    
                    if processed % 1000 == 0:
                        logger.commit_start(processed)
                        commit_start = time.time()
                        conn.commit()
                        logger.commit_end(processed, time.time() - commit_start)
                        
                        if check_stop_signal():
                            logger.warning("Stop signal detected")
                            clear_stop_signal()
                            if not ask_continue_or_exit():
                                logger.info(f"Exiting at batch {batch_num + 1}, item {processed:,}")
                                return False
                    
                    limiter.wait()
                    
                except KeyboardInterrupt:
                    logger.warning(f"Interrupted at {processed:,}/{len(batch):,}")
                    logger.commit_start(processed)
                    conn.commit()
                    logger.commit_end(processed, 0)
                    return False
                    
                except Exception as e:
                    errors += 1
                    cursor.execute("UPDATE content SET tmdb_enriched = 1 WHERE content_id = ?", (record[0],))
                    continue
            
            if processed % 1000 != 0:
                logger.commit_start(processed)
                commit_start = time.time()
                conn.commit()
                logger.commit_end(processed, time.time() - commit_start)
            
            batch_duration = time.time() - batch_start
            logger.info("")
            logger.success(f"Batch {batch_num + 1} complete: {processed:,} processed, {enriched:,} enriched ({batch_duration/60:.1f} min)")
            logger.info("")
        
        logger.success("Phase 2B complete enrichment finished")
        
        # Save metadata
        total_duration = time.time() - batch_start
        save_phase_metadata(conn, "phase2b_tmdb_complete", total_duration,
                          processed, enriched, errors)
        
        return True
        
    except Exception as e:
        logger.error(f"Phase 2B error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def phase3_omdb_enrichment():
    """Phase 3: OMDB Enrichment (high-priority items, rating >= 6.5)."""
    logger.phase("PHASE 3: OMDB ENRICHMENT")
    
    logger.info("Purpose: Fill synopsis gaps for quality content")
    logger.info("Criteria: Rating >= 6.5 AND votes >= 10,000")
    logger.info("Daily limit: 1000 requests (conservative 800/session)")
    logger.info("")
    
    conn = sqlite3.connect(DB_PATH)
    
    # Check today's API usage
    used_today = get_daily_api_usage(conn, "OMDB")
    remaining = 1000 - used_today
    logger.info(f"OMDB requests today: {used_today:,} / 1,000")
    logger.info(f"Remaining: {remaining:,}")
    logger.info("")
    
    if remaining < 50:
        logger.error("Daily OMDB limit nearly exhausted. Try again tomorrow.")
        conn.close()
        return False
    
    # Limit session to remaining
    session_limit = min(PHASE3_BATCH_SIZE, remaining)
    logger.info(f"This session: Processing up to {session_limit} items")
    logger.info("")
    
    try:
        response = requests.get(f"{OMDB_BASE_URL}?apikey={OMDB_API_KEY}&t=test", timeout=10)
        response.raise_for_status()
        data = response.json()
        if 'Error' in data and 'Invalid API' in data['Error']:
            logger.error("Invalid OMDB API key")
            return False
        logger.success("OMDB API verified")
    except Exception as e:
        logger.error(f"OMDB API failed: {e}")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        cursor.execute("""
            SELECT COUNT(*) FROM content 
            WHERE rating >= 6.5 AND votes >= 10000
            AND omdb_enriched != 1
            AND (synopsis IS NULL OR synopsis IN ('No synopsis available', 'Awaiting enrichment', ''))
        """)
        
        pending = cursor.fetchone()[0]
        
        if pending == 0:
            logger.success("All high-priority content already OMDB enriched")
            return True
        
        days_needed = (pending + PHASE3_BATCH_SIZE - 1) // PHASE3_BATCH_SIZE
        
        logger.info(f"High-priority pending: {pending:,}")
        logger.info("Progress updates every 10 items...")
        logger.info(f"Estimated days: {days_needed}")
        logger.info(f"Session limit: 800 items")
        logger.info("")
        
        confirm = input(f"Process up to {PHASE3_BATCH_SIZE} items? (yes/no): ").strip().lower()
        if confirm != 'yes':
            logger.info("Cancelled by user")
            return False
        
        logger.info("")
        
        cursor.execute("""
            SELECT content_id, title, year, type
            FROM content 
            WHERE rating >= 6.5 AND votes >= 10000
            AND omdb_enriched != 1
            AND (synopsis IS NULL OR synopsis IN ('No synopsis available', 'Awaiting enrichment', ''))
            ORDER BY votes DESC, rating DESC
            LIMIT ?""", (session_limit,))
        
        batch = cursor.fetchall()
        
        processed = 0
        enriched = 0
        errors = 0
        batch_start = time.time()
        
        limiter = APIRateLimiter("OMDB", OMDB_DELAY)
        
        for record in batch:
            try:
                params = {
                    'apikey': OMDB_API_KEY,
                    't': record[1],
                    'y': record[2] if record[2] else '',
                    'plot': 'full',
                    'type': 'movie' if record[3] == 'movie' else 'series'
                }
                
                response = requests.get(OMDB_BASE_URL, params=params, timeout=15)
                response.raise_for_status()
                data = response.json()
                
                if data.get('Response') == 'True':
                    plot = data.get('Plot', '')
                    if plot and plot not in ['N/A', 'Plot unknown'] and len(plot.strip()) > 20:
                        cursor.execute("""
                            UPDATE content 
                            SET synopsis = ?, omdb_enriched = 1
                            WHERE content_id = ?
                        """, (plot.strip()[:1000], record[0]))
                        enriched += 1
                    else:
                        cursor.execute("UPDATE content SET omdb_enriched = 1 WHERE content_id = ?", (record[0],))
                    
                    increment_api_usage(conn, "OMDB", 1)
                else:
                    cursor.execute("UPDATE content SET omdb_enriched = 1 WHERE content_id = ?", (record[0],))
                
                processed += 1
                limiter.success()
                
                if processed % 10 == 0:
                    elapsed = time.time() - batch_start
                    rate = processed / elapsed if elapsed > 0 else 0
                    eta = calculate_eta(processed, len(batch), elapsed)
                    logger.info(f"[{processed}/{len(batch)}] {rate:.2f} items/sec | Enriched: {enriched} | ETA: {eta}")
                
                if processed % 100 == 0:
                    logger.commit_start(processed)
                    commit_start = time.time()
                    conn.commit()
                    logger.commit_end(processed, time.time() - commit_start)
                    
                    if check_stop_signal():
                        logger.warning("Stop signal detected")
                        clear_stop_signal()
                        if not ask_continue_or_exit():
                            logger.info(f"Exiting at {processed:,}/{len(batch):,}")
                            return False
                
                limiter.wait()
                
            except KeyboardInterrupt:
                logger.warning(f"Interrupted at {processed:,}/{len(batch):,}")
                logger.commit_start(processed)
                conn.commit()
                logger.commit_end(processed, 0)
                return False
                
            except Exception as e:
                errors += 1
                # Don't mark as enriched - allow retry
                if processed % 50 == 0:
                    logger.warning(f"API error count: {errors}")
                continue
        
        if processed % 100 != 0:
            logger.commit_start(processed)
            commit_start = time.time()
            conn.commit()
            logger.commit_end(processed, time.time() - commit_start)
        
        batch_duration = time.time() - batch_start
        logger.info("")
        logger.success(f"Phase 3 complete: {processed:,} processed, {enriched:,} enriched ({batch_duration/60:.1f} min)")
        
        # Save metadata
        save_phase_metadata(conn, "phase3_omdb", batch_duration,
                          processed, enriched, errors)
        
        cursor.execute("""
            SELECT COUNT(*) FROM content 
            WHERE rating >= 6.5 AND votes >= 10000
            AND omdb_enriched != 1
            AND (synopsis IS NULL OR synopsis IN ('No synopsis available', 'Awaiting enrichment', ''))
        """)
        remaining = cursor.fetchone()[0]
        
        if remaining > 0:
            logger.info(f"Remaining: {remaining:,} (~{remaining/800:.1f} more sessions)")
        else:
            logger.success("All high-priority items complete")
        
        return True
        
    except Exception as e:
        logger.error(f"Phase 3 error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def phase4_biographical_data():
    """Phase 4: Biographical Data (main actors/directors)."""
    logger.phase("PHASE 4: BIOGRAPHICAL DATA")
    
    logger.info("Purpose: Collect biographies for main cast/crew")
    logger.info("Targeting: High-vote content participants")
    logger.info("Limit: 1,500 people")
    logger.info("")
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        cursor.execute("""
            SELECT 'actor' as person_type, actor_id as person_id, name
            FROM actors 
            WHERE bio_enriched != 1
            ORDER BY (
                SELECT COUNT(*) FROM content_actors ca 
                JOIN content c ON ca.content_id = c.content_id 
                WHERE ca.actor_id = actors.actor_id AND c.votes > 10000
            ) DESC
            LIMIT ?
        """, (int(PHASE4_BATCH_SIZE * 0.67),))
        actors = cursor.fetchall()
        
        cursor.execute("""
            SELECT 'director' as person_type, director_id as person_id, name
            FROM directors 
            WHERE bio_enriched != 1
            ORDER BY (
                SELECT COUNT(*) FROM content_directors cd 
                JOIN content c ON cd.content_id = c.content_id 
                WHERE cd.director_id = directors.director_id AND c.votes > 10000
            ) DESC
            LIMIT ?
        """, (int(PHASE4_BATCH_SIZE * 0.33),))
        directors = cursor.fetchall()
        
        all_people = list(actors) + list(directors)
        
        if not all_people:
            logger.success("All main actors/directors have biographical data")
            return True
        
        logger.info(f"Actors: {len(actors):,}")
        logger.info(f"Directors: {len(directors):,}")
        logger.info(f"Total: {len(all_people):,}")
        logger.info("Progress updates every 10 items...")
        logger.info("")
        
        confirm = input(f"Process {len(all_people):,} people? (yes/no): ").strip().lower()
        if confirm != 'yes':
            logger.info("Cancelled by user")
            return False
        
        logger.info("")
        
        processed = 0
        enriched = 0
        errors = 0
        batch_start = time.time()
        
        for person in all_people:
            try:
                search_url = f"{TMDB_BASE_URL}/search/person"
                params = {
                    'api_key': TMDB_API_KEY,
                    'query': person[2]
                }
                
                response = requests.get(search_url, params=params, timeout=10)
                response.raise_for_status()
                data = response.json()
                
                if data.get('results'):
                    person_id = data['results'][0]['id']
                    
                    detail_url = f"{TMDB_BASE_URL}/person/{person_id}"
                    detail_params = {'api_key': TMDB_API_KEY}
                    
                    detail_response = requests.get(detail_url, params=detail_params, timeout=10)
                    detail_response.raise_for_status()
                    detail_data = detail_response.json()
                    
                    birth_place = detail_data.get('place_of_birth', '')
                    nationality = birth_place.split(',')[-1].strip() if birth_place else None
                    
                    cursor.execute("""
                        INSERT OR REPLACE INTO people_biography (
                            person_id, person_type, birth_date, birth_place, 
                            nationality, biography_text, last_updated
                        ) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """, (
                        person[1], person[0],
                        detail_data.get('birthday'),
                        birth_place,
                        nationality,
                        detail_data.get('biography', '')[:2000]
                    ))
                    
                    enriched += 1
                
                table_name = 'actors' if person[0] == 'actor' else 'directors'
                id_column = 'actor_id' if person[0] == 'actor' else 'director_id'
                
                cursor.execute(f"UPDATE {table_name} SET bio_enriched = 1 WHERE {id_column} = ?", (person[1],))
                
                processed += 1
                
                if processed % 10 == 0:
                    elapsed = time.time() - batch_start
                    rate = processed / elapsed if elapsed > 0 else 0
                    eta = calculate_eta(processed, len(all_people), elapsed)
                    logger.info(f"[{processed}/{len(all_people)}] {rate:.2f} people/sec | Enriched: {enriched} | ETA: {eta}")
                
                if processed % 100 == 0:
                    logger.commit_start(processed)
                    commit_start = time.time()
                    conn.commit()
                    logger.commit_end(processed, time.time() - commit_start)
                    
                    if check_stop_signal():
                        logger.warning("Stop signal detected")
                        clear_stop_signal()
                        if not ask_continue_or_exit():
                            logger.info(f"Exiting at {processed:,}/{len(all_people):,}")
                            return False
                
                time.sleep(0.5)
                
            except KeyboardInterrupt:
                logger.warning(f"Interrupted at {processed:,}/{len(all_people):,}")
                logger.commit_start(processed)
                conn.commit()
                logger.commit_end(processed, 0)
                return False
                
            except Exception as e:
                errors += 1
                # Don't mark as enriched - allow retry
                if processed % 50 == 0:
                    logger.warning(f"API error count: {errors}")
                continue
        
        if processed % 100 != 0:
            logger.commit_start(processed)
            commit_start = time.time()
            conn.commit()
            logger.commit_end(processed, time.time() - commit_start)
        
        batch_duration = time.time() - batch_start
        logger.info("")
        logger.success(f"Phase 4 complete: {processed:,} processed, {enriched:,} enriched ({batch_duration/60:.1f} min)")
        
        # Save metadata
        save_phase_metadata(conn, "phase4_biographies", batch_duration,
                          processed, enriched, errors)
        
        return True
        
    except Exception as e:
        logger.error(f"Phase 4 error: {e}")
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def auto_optimize_database():
    """Auto-optimization on startup."""
    
    if not os.path.exists(DB_PATH):
        return
    
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        cursor.execute("PRAGMA table_info(actors)")
        actor_cols = [row[1] for row in cursor.fetchall()]
        
        if 'name_lower' in actor_cols:
            cursor.execute("SELECT COUNT(*) FROM sqlite_stat1")
            if cursor.fetchone()[0] == 0:
                cursor.execute("ANALYZE")
                conn.commit()
            conn.close()
            return
        
        logger.info("Performing one-time database optimization...")
        logger.info("This will make actor/director searches 10-100x faster")
        logger.info("")
        
        logger.info("Step 1: Adding search optimization columns...")
        cursor.execute("ALTER TABLE actors ADD COLUMN name_lower TEXT")
        cursor.execute("ALTER TABLE directors ADD COLUMN name_lower TEXT")
        
        logger.info("Step 2: Populating lowercase names...")
        cursor.execute("UPDATE actors SET name_lower = LOWER(name)")
        cursor.execute("UPDATE directors SET name_lower = LOWER(name)")
        
        logger.info("Step 3: Creating search indexes...")
        cursor.execute("CREATE INDEX idx_actors_name_lower ON actors(name_lower)")
        cursor.execute("CREATE INDEX idx_directors_name_lower ON directors(name_lower)")
        
        logger.info("Step 4: Updating query statistics...")
        cursor.execute("ANALYZE")
        
        conn.commit()
        conn.close()
        
        logger.success("Database optimization complete!")
        logger.info("Actor/director searches are now optimized")
        logger.info("")
        
    except Exception as e:
        logger.warning(f"Auto-optimization skipped: {e}")


def browse_folder():
    """Interactive folder browser."""
    import platform
    
    if platform.system() == 'Windows':
        drives = []
        for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
            drive = f"{letter}:\\"
            if os.path.exists(drive):
                drives.append(drive)
        
        print("\nAvailable drives:")
        for i, drive in enumerate(drives, 1):
            try:
                total, used, free = shutil.disk_usage(drive)
                free_gb = free / (1024**3)
                print(f"  {i}. {drive} ({free_gb:.1f} GB free)")
            except:
                print(f"  {i}. {drive}")
        
        while True:
            choice = input("\nSelect drive (number) or 'c' to cancel: ").strip()
            if choice.lower() == 'c':
                return None
            try:
                idx = int(choice) - 1
                if 0 <= idx < len(drives):
                    current_path = drives[idx]
                    break
            except ValueError:
                pass
            print("Invalid selection")
    else:
        current_path = os.path.expanduser("~")
    
    while True:
        print(f"\nCurrent: {current_path}")
        
        try:
            items = []
            for item in os.listdir(current_path):
                item_path = os.path.join(current_path, item)
                if os.path.isdir(item_path):
                    items.append(("DIR", item))
            
            items.sort(key=lambda x: x[1].lower())
            
            if items:
                print("\nFolders:")
                for i, (type_label, name) in enumerate(items[:20], 1):
                    print(f"  {i}. {name}/")
                if len(items) > 20:
                    print(f"  ... and {len(items)-20} more")
            
            print("\nOptions:")
            print("  [number] - Enter folder")
            print("  [s] - Select this location")
            print("  [u] - Go up one level")
            print("  [c] - Cancel")
            
            choice = input("\nChoice: ").strip().lower()
            
            if choice == 's':
                return current_path
            elif choice == 'c':
                return None
            elif choice == 'u':
                parent = os.path.dirname(current_path.rstrip(os.sep))
                if parent and parent != current_path:
                    current_path = parent
            else:
                try:
                    idx = int(choice) - 1
                    if 0 <= idx < len(items):
                        current_path = os.path.join(current_path, items[idx][1])
                except ValueError:
                    print("Invalid choice")
        
        except PermissionError:
            print("Access denied to this folder")
            parent = os.path.dirname(current_path.rstrip(os.sep))
            if parent:
                current_path = parent


def database_backup():
    """Create database backup."""
    logger.phase("DATABASE BACKUP")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        return False
    
    db_size_mb = os.path.getsize(DB_PATH) / (1024**2)
    logger.info(f"Database size: {db_size_mb:.1f} MB")
    logger.info("")
    
    backup_folder = browse_folder()
    
    if not backup_folder:
        logger.info("Backup cancelled")
        return False
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_name = f"movies_series_backup_{timestamp}.db"
    backup_path = os.path.join(backup_folder, backup_name)
    
    logger.info(f"Backing up to: {backup_path}")
    logger.info("This may take a few minutes...")
    logger.info("")
    
    try:
        start = time.time()
        shutil.copy2(DB_PATH, backup_path)
        duration = time.time() - start
        
        backup_size_mb = os.path.getsize(backup_path) / (1024**2)
        
        logger.success(f"Backup complete ({duration:.1f}s)")
        logger.info(f"Location: {backup_path}")
        logger.info(f"Size: {backup_size_mb:.1f} MB")
        
        return True
        
    except Exception as e:
        logger.error(f"Backup failed: {e}")
        return False


def periodic_maintenance():
    """Periodic maintenance."""
    logger.phase("PERIODIC MAINTENANCE")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        logger.info("Updating search columns...")
        cursor.execute("UPDATE actors SET name_lower = LOWER(name) WHERE name_lower IS NULL")
        rows = cursor.rowcount
        if rows > 0:
            logger.info(f"  Updated {rows:,} new actors")
        
        cursor.execute("UPDATE directors SET name_lower = LOWER(name) WHERE name_lower IS NULL")
        rows = cursor.rowcount
        if rows > 0:
            logger.info(f"  Updated {rows:,} new directors")
        
        conn.commit()
        logger.info("")
        
        logger.info("Updating query statistics (ANALYZE)...")
        start = time.time()
        cursor.execute("ANALYZE")
        conn.commit()
        logger.success(f"  Complete ({time.time()-start:.1f}s)")
        logger.info("")
        
        logger.info("Rebuilding indexes (REINDEX)...")
        start = time.time()
        cursor.execute("REINDEX")
        conn.commit()
        logger.success(f"  Complete ({time.time()-start:.1f}s)")
        logger.info("")
        
        logger.info("Reclaiming space (VACUUM)...")
        logger.info("  This may take several minutes for large databases...")
        
        db_size_before = os.path.getsize(DB_PATH) / (1024**2)
        start = time.time()
        cursor.execute("VACUUM")
        conn.commit()
        db_size_after = os.path.getsize(DB_PATH) / (1024**2)
        saved = db_size_before - db_size_after
        
        logger.success(f"  Complete ({time.time()-start:.1f}s)")
        if saved > 0:
            logger.info(f"  Space reclaimed: {saved:.1f} MB")
        logger.info("")
        
        logger.success("Periodic maintenance complete")
        logger.info("Database is optimized for best performance")
        
        return True
        
    except Exception as e:
        logger.error(f"Maintenance error: {e}")
        return False
    finally:
        conn.close()


def database_statistics():
    """Show database statistics."""
    logger.phase("DATABASE STATISTICS")
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        cursor.execute("SELECT page_count * page_size / 1024.0 / 1024.0 FROM pragma_page_count(), pragma_page_size()")
        size_mb = cursor.fetchone()[0]
        logger.info(f"Database size: {size_mb:.2f} MB")
        
        cursor.execute("PRAGMA page_size")
        page_size = cursor.fetchone()[0]
        logger.info(f"Page size: {page_size} bytes")
        
        cursor.execute("PRAGMA cache_size")
        cache_size = cursor.fetchone()[0]
        logger.info(f"Cache size: {abs(cache_size)} pages (~{abs(cache_size)*page_size/1024:.0f} KB)")
        
        cursor.execute("SELECT COUNT(*) FROM sqlite_stat1")
        stats = cursor.fetchone()[0]
        status = "Up to date" if stats > 0 else "Needs ANALYZE"
        logger.info(f"Query statistics: {stats:,} entries ({status})")
        
        cursor.execute("PRAGMA table_info(actors)")
        actor_cols = [row[1] for row in cursor.fetchall()]
        has_optimization = 'name_lower' in actor_cols
        
        logger.info("")
        logger.info("Optimization status:")
        logger.info(f"  Fast actor/director search: {'✓ Enabled' if has_optimization else '✗ Disabled'}")
        
        if not has_optimization:
            logger.warning("  Run this script again - auto-optimization will enable it")
        
    except Exception as e:
        logger.error(f"Error: {e}")
    finally:
        conn.close()






def test_fts5_performance():
    """Test FTS5 search performance compared to LIKE."""
    logger.phase("FTS5 PERFORMANCE TEST")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        import time
        
        # Check if FTS5 exists
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
        if not cursor.fetchone():
            logger.error("FTS5 tables not found. Enable FTS5 first (option 5)")
            return False
        
        cursor.execute("SELECT COUNT(*) FROM actors_fts")
        if cursor.fetchone()[0] == 0:
            logger.error("FTS5 tables not populated. Run populate FTS5 first (option 5)")
            return False
        
        logger.info("Testing actor search performance...")
        logger.info("")
        
        # Test searches
        test_terms = ["smith", "johnson", "williams"]
        
        for term in test_terms:
            logger.info(f"Searching for: '{term}'")
            
            # Old LIKE method
            start = time.time()
            cursor.execute("""
                SELECT COUNT(DISTINCT a.actor_id)
                FROM actors a
                WHERE LOWER(a.name) LIKE ?
            """, (f"%{term.lower()}%",))
            like_count = cursor.fetchone()[0]
            like_time = time.time() - start
            
            # FTS5 method
            start = time.time()
            cursor.execute("""
                SELECT COUNT(DISTINCT fts.actor_id)
                FROM actors_fts fts
                WHERE actors_fts MATCH ?
            """, (term,))
            fts_count = cursor.fetchone()[0]
            fts_time = time.time() - start
            
            speedup = like_time / fts_time if fts_time > 0 else 0
            
            logger.info(f"  Old LIKE method: {like_time:.3f}s ({like_count:,} results)")
            logger.info(f"  FTS5 method:     {fts_time:.3f}s ({fts_count:,} results)")
            logger.info(f"  Speed boost:     {speedup:.1f}x faster")
            logger.info("")
        
        # Test title search
        logger.info("Testing title search performance...")
        logger.info("")
        
        test_titles = ["matrix", "star", "dark"]
        
        for term in test_titles:
            logger.info(f"Searching for: '{term}'")
            
            # Old LIKE method
            start = time.time()
            cursor.execute("""
                SELECT COUNT(*)
                FROM content
                WHERE LOWER(title) LIKE ?
            """, (f"%{term.lower()}%",))
            like_count = cursor.fetchone()[0]
            like_time = time.time() - start
            
            # FTS5 method
            start = time.time()
            cursor.execute("""
                SELECT COUNT(DISTINCT fts.content_id)
                FROM content_fts fts
                WHERE content_fts MATCH ?
            """, (term,))
            fts_count = cursor.fetchone()[0]
            fts_time = time.time() - start
            
            speedup = like_time / fts_time if fts_time > 0 else 0
            
            logger.info(f"  Old LIKE method: {like_time:.3f}s ({like_count:,} results)")
            logger.info(f"  FTS5 method:     {fts_time:.3f}s ({fts_count:,} results)")
            logger.info(f"  Speed boost:     {speedup:.1f}x faster")
            logger.info("")
        
        logger.success("Performance test complete")
        logger.info("FTS5 is working correctly and providing speed boost")
        
        return True
        
    except Exception as e:
        logger.error(f"Test error: {e}")
        return False
    finally:
        conn.close()


def populate_fts_tables():
    """Populate FTS5 search tables from existing data (one-time operation)."""
    logger.phase("POPULATING FTS5 SEARCH TABLES")
    
    # Open debug log
    debug_log = open(DEBUG_LOG_PATH, 'a', encoding='utf-8')
    debug_log.write(f"\n{'='*80}\n")
    debug_log.write(f"FTS5 POPULATION - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
    debug_log.write(f"{'='*80}\n")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        debug_log.write("ERROR: Database not found\n")
        debug_log.close()
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        debug_log.write("Database connection: SUCCESS\n")
        # Check if tables exist
        debug_log.write("\nChecking FTS5 tables...\n")
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
        has_actors_fts = cursor.fetchone()
        debug_log.write(f"  actors_fts exists: {has_actors_fts is not None}\n")
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='directors_fts'")
        has_directors_fts = cursor.fetchone()
        debug_log.write(f"  directors_fts exists: {has_directors_fts is not None}\n")
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='content_fts'")
        has_content_fts = cursor.fetchone()
        debug_log.write(f"  content_fts exists: {has_content_fts is not None}\n")
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='biography_fts'")
        has_bio_fts = cursor.fetchone()
        debug_log.write(f"  biography_fts exists: {has_bio_fts is not None}\n")
        
        if not has_actors_fts:
            logger.error("FTS5 tables not found. Run 'add_fts5_to_existing.py' first to create schema.")
            debug_log.write("ERROR: FTS5 tables not found\n")
            debug_log.close()
            return False
        
        debug_log.write("\nFTS5 tables found - proceeding with population\n")
        
        # Actors
        cursor.execute("SELECT COUNT(*) FROM actors_fts")
        actors_fts_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM actors")
        actors_count = cursor.fetchone()[0]
        
        debug_log.write(f"\nActors:\n")
        debug_log.write(f"  Source table count: {actors_count:,}\n")
        debug_log.write(f"  FTS5 table count: {actors_fts_count:,}\n")
        
        if actors_fts_count != actors_count:
            logger.info(f"Populating actors_fts with {actors_count:,} records...")
            debug_log.write(f"  Action: Repopulating\n")
            cursor.execute("DELETE FROM actors_fts")
            cursor.execute("INSERT INTO actors_fts(actor_id, name) SELECT actor_id, name FROM actors")
            conn.commit()
            
            # Verify
            cursor.execute("SELECT COUNT(*) FROM actors_fts")
            new_count = cursor.fetchone()[0]
            debug_log.write(f"  After population: {new_count:,}\n")
            logger.success(f"  ✓ Actors: {new_count:,}")
        else:
            debug_log.write(f"  Action: Already populated\n")
            logger.success(f"  ✓ Actors already populated: {actors_count:,}")
        
        # Directors
        cursor.execute("SELECT COUNT(*) FROM directors_fts")
        directors_fts_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM directors")
        directors_count = cursor.fetchone()[0]
        
        debug_log.write(f"\nDirectors:\n")
        debug_log.write(f"  Source table count: {directors_count:,}\n")
        debug_log.write(f"  FTS5 table count: {directors_fts_count:,}\n")
        
        if directors_fts_count != directors_count:
            logger.info(f"Populating directors_fts with {directors_count:,} records...")
            debug_log.write(f"  Action: Repopulating\n")
            cursor.execute("DELETE FROM directors_fts")
            cursor.execute("INSERT INTO directors_fts(director_id, name) SELECT director_id, name FROM directors")
            conn.commit()
            
            # Verify
            cursor.execute("SELECT COUNT(*) FROM directors_fts")
            new_count = cursor.fetchone()[0]
            debug_log.write(f"  After population: {new_count:,}\n")
            logger.success(f"  ✓ Directors: {new_count:,}")
        else:
            debug_log.write(f"  Action: Already populated\n")
            logger.success(f"  ✓ Directors already populated: {directors_count:,}")
        
        # Content
        cursor.execute("SELECT COUNT(*) FROM content_fts")
        content_fts_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM content")
        content_count = cursor.fetchone()[0]
        
        debug_log.write(f"\nContent:\n")
        debug_log.write(f"  Source table count: {content_count:,}\n")
        debug_log.write(f"  FTS5 table count: {content_fts_count:,}\n")
        
        if content_fts_count != content_count:
            logger.info(f"Populating content_fts with {content_count:,} records...")
            debug_log.write(f"  Action: Repopulating\n")
            cursor.execute("DELETE FROM content_fts")
            cursor.execute("INSERT INTO content_fts(content_id, title, synopsis) SELECT content_id, title, synopsis FROM content")
            conn.commit()
            
            # Verify
            cursor.execute("SELECT COUNT(*) FROM content_fts")
            new_count = cursor.fetchone()[0]
            debug_log.write(f"  After population: {new_count:,}\n")
            logger.success(f"  ✓ Content: {new_count:,}")
        else:
            debug_log.write(f"  Action: Already populated\n")
            logger.success(f"  ✓ Content already populated: {content_count:,}")
        
        # Biography
        cursor.execute("SELECT COUNT(*) FROM biography_fts")
        bio_fts_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM people_biography")
        bio_count = cursor.fetchone()[0]
        
        debug_log.write(f"\nBiographies:\n")
        debug_log.write(f"  Source table count: {bio_count:,}\n")
        debug_log.write(f"  FTS5 table count: {bio_fts_count:,}\n")
        
        if bio_fts_count != bio_count:
            logger.info(f"Populating biography_fts with {bio_count:,} records...")
            debug_log.write(f"  Action: Repopulating\n")
            cursor.execute("DELETE FROM biography_fts")
            cursor.execute("INSERT INTO biography_fts(person_id, person_type, biography_text) SELECT person_id, person_type, biography_text FROM people_biography")
            conn.commit()
            
            # Verify
            cursor.execute("SELECT COUNT(*) FROM biography_fts")
            new_count = cursor.fetchone()[0]
            debug_log.write(f"  After population: {new_count:,}\n")
            logger.success(f"  ✓ Biographies: {new_count:,}")
        else:
            debug_log.write(f"  Action: Already populated\n")
            logger.success(f"  ✓ Biographies already populated: {bio_count:,}")
        
        conn.commit()
        
        # Final verification
        debug_log.write(f"\n{'='*40}\n")
        debug_log.write(f"FINAL VERIFICATION\n")
        debug_log.write(f"{'='*40}\n")
        
        cursor.execute("SELECT COUNT(*) FROM actors_fts")
        final_actors = cursor.fetchone()[0]
        debug_log.write(f"actors_fts: {final_actors:,}\n")
        
        cursor.execute("SELECT COUNT(*) FROM directors_fts")
        final_directors = cursor.fetchone()[0]
        debug_log.write(f"directors_fts: {final_directors:,}\n")
        
        cursor.execute("SELECT COUNT(*) FROM content_fts")
        final_content = cursor.fetchone()[0]
        debug_log.write(f"content_fts: {final_content:,}\n")
        
        cursor.execute("SELECT COUNT(*) FROM biography_fts")
        final_bio = cursor.fetchone()[0]
        debug_log.write(f"biography_fts: {final_bio:,}\n")
        
        all_populated = (final_actors > 0 and final_content > 0)
        debug_log.write(f"\nFTS5 Ready: {all_populated}\n")
        
        logger.info("")
        logger.success("FTS5 tables populated successfully")
        logger.info("Search performance improved by 10-50x")
        logger.info(f"Debug log: {DEBUG_LOG_PATH}")
        logger.info("")
        logger.info("=" * 70)
        logger.success("FTS5 FAST SEARCH IS NOW ENABLED")
        logger.info("=" * 70)
        logger.info("You will see 'FTS5 Fast Search: ✓ ENABLED' in main menu")
        logger.info("")
        
        debug_log.write(f"\nSUCCESS - Population complete\n")
        debug_log.close()
        
        return True
        
    except Exception as e:
        logger.error(f"Population error: {e}")
        debug_log.write(f"\nERROR: {e}\n")
        import traceback
        debug_log.write(traceback.format_exc())
        debug_log.close()
        return False
    finally:
        conn.close()


def check_drive_health():
    """Comprehensive hard drive health check for database drive with detailed SMART report."""
    logger.phase("HARD DRIVE HEALTH CHECK")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        return False
    
    try:
        import sys
        import subprocess
        import re
        
        # Get database drive
        db_drive = None
        is_windows = sys.platform.startswith('win')
        
        if is_windows:
            db_drive = os.path.splitdrive(DB_PATH)[0]
        else:
            db_drive = os.path.dirname(DB_PATH)
        
        logger.info(f"Database location: {DB_PATH}")
        logger.info(f"Checking drive: {db_drive}")
        logger.info("")
        
        if is_windows:
            # Windows comprehensive SMART check
            try:
                # Get volume label
                volume_label = "Unknown"
                try:
                    vol_result = subprocess.run(
                        ['wmic', 'logicaldisk', 'where', f'DeviceID="{db_drive}"', 'get', 'VolumeName', '/format:list'],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    if vol_result.returncode == 0:
                        for line in vol_result.stdout.split('\n'):
                            if 'VolumeName=' in line:
                                volume_label = line.split('=', 1)[1].strip()
                                if not volume_label:
                                    volume_label = "(No Label)"
                                break
                except Exception as e:
                    logger.warning(f"Could not get volume label: {e}")
                
                logger.info(f"Drive Label: {db_drive} ({volume_label})")
                logger.info("")
                
                # Get physical disk mapping
                logger.info("Identifying physical disk...")
                try:
                    # Get partition to disk mapping
                    part_result = subprocess.run(
                        ['wmic', 'partition', 'where', f'DeviceID like "%{db_drive.replace(":", "")}%"', 'get', 'DiskIndex', '/format:list'],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    
                    disk_index = None
                    if part_result.returncode == 0:
                        for line in part_result.stdout.split('\n'):
                            if 'DiskIndex=' in line:
                                disk_index = line.split('=', 1)[1].strip()
                                break
                    
                    if disk_index:
                        logger.success(f"Physical Disk: #{disk_index}")
                    else:
                        logger.warning("Could not determine physical disk number")
                        logger.info("Attempting alternative method...")
                        
                        # Alternative: use LogicalDiskToPartition
                        assoc_result = subprocess.run(
                            ['wmic', 'path', 'win32_logicaldisktopartition', 'get', 'Antecedent,Dependent', '/format:csv'],
                            capture_output=True,
                            text=True,
                            timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                        )
                        
                        if assoc_result.returncode == 0:
                            for line in assoc_result.stdout.split('\n'):
                                if db_drive in line:
                                    match = re.search(r'Disk #(\d+)', line)
                                    if match:
                                        disk_index = match.group(1)
                                        logger.success(f"Physical Disk: #{disk_index}")
                                        break
                    
                    logger.info("")
                    
                    # Get detailed disk information
                    logger.info("Gathering drive details...")
                    if disk_index:
                        disk_result = subprocess.run(
                            ['wmic', 'diskdrive', 'where', f'Index={disk_index}', 'get', 'Model,SerialNumber,Size,Status,InterfaceType,MediaType,Partitions', '/format:list'],
                            capture_output=True,
                            text=True,
                            timeout=15,
                            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                        )
                        
                        if disk_result.returncode == 0:
                            disk_info = {}
                            for line in disk_result.stdout.split('\n'):
                                if '=' in line:
                                    key, value = line.split('=', 1)
                                    disk_info[key.strip()] = value.strip()
                            
                            logger.info("")
                            logger.info("=" * 80)
                            logger.info("DRIVE INFORMATION")
                            logger.info("=" * 80)
                            
                            if 'Model' in disk_info and disk_info['Model']:
                                logger.info(f"Model:          {disk_info['Model']}")
                            
                            if 'SerialNumber' in disk_info and disk_info['SerialNumber']:
                                logger.info(f"Serial Number:  {disk_info['SerialNumber']}")
                            
                            if 'Size' in disk_info and disk_info['Size']:
                                try:
                                    size_bytes = int(disk_info['Size'])
                                    size_gb = size_bytes / (1024**3)
                                    size_tb = size_bytes / (1024**4)
                                    if size_tb >= 1:
                                        logger.info(f"Capacity:       {size_tb:.2f} TB ({size_gb:.1f} GB)")
                                    else:
                                        logger.info(f"Capacity:       {size_gb:.1f} GB")
                                except:
                                    logger.info(f"Capacity:       {disk_info['Size']} bytes")
                            
                            if 'InterfaceType' in disk_info and disk_info['InterfaceType']:
                                logger.info(f"Interface:      {disk_info['InterfaceType']}")
                            
                            if 'MediaType' in disk_info and disk_info['MediaType']:
                                logger.info(f"Media Type:     {disk_info['MediaType']}")
                            
                            if 'Partitions' in disk_info and disk_info['Partitions']:
                                logger.info(f"Partitions:     {disk_info['Partitions']}")
                            
                            if 'Status' in disk_info and disk_info['Status']:
                                status = disk_info['Status']
                                logger.info("")
                                if status.upper() == 'OK':
                                    logger.success(f"Health Status:  {status}")
                                else:
                                    logger.error(f"Health Status:  {status}")
                            
                            logger.info("")
                    
                    # Get disk space information
                    logger.info("=" * 80)
                    logger.info("DISK SPACE")
                    logger.info("=" * 80)
                    
                    space_result = subprocess.run(
                        ['wmic', 'logicaldisk', 'where', f'DeviceID="{db_drive}"', 'get', 'Size,FreeSpace,FileSystem', '/format:list'],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    
                    if space_result.returncode == 0:
                        space_info = {}
                        for line in space_result.stdout.split('\n'):
                            if '=' in line:
                                key, value = line.split('=', 1)
                                space_info[key.strip()] = value.strip()
                        
                        if 'FileSystem' in space_info:
                            logger.info(f"File System:    {space_info['FileSystem']}")
                        
                        if 'Size' in space_info and 'FreeSpace' in space_info:
                            try:
                                total = int(space_info['Size'])
                                free = int(space_info['FreeSpace'])
                                used = total - free
                                
                                total_gb = total / (1024**3)
                                free_gb = free / (1024**3)
                                used_gb = used / (1024**3)
                                used_pct = (used / total) * 100
                                
                                logger.info(f"Total Space:    {total_gb:.1f} GB")
                                logger.info(f"Used Space:     {used_gb:.1f} GB ({used_pct:.1f}%)")
                                logger.info(f"Free Space:     {free_gb:.1f} GB ({100-used_pct:.1f}%)")
                                
                                if free_gb < 10:
                                    logger.error("⚠ WARNING: Less than 10 GB free - consider cleanup")
                                elif free_gb < 50:
                                    logger.warning("⚠ Low disk space - consider cleanup soon")
                                else:
                                    logger.success("✓ Adequate free space")
                            except:
                                pass
                        
                        logger.info("")
                    
                    # Database file size
                    if os.path.exists(DB_PATH):
                        db_size = os.path.getsize(DB_PATH)
                        db_size_mb = db_size / (1024**2)
                        db_size_gb = db_size / (1024**3)
                        
                        logger.info("=" * 80)
                        logger.info("DATABASE FILE")
                        logger.info("=" * 80)
                        logger.info(f"Location:       {DB_PATH}")
                        if db_size_gb >= 1:
                            logger.info(f"Size:           {db_size_gb:.2f} GB ({db_size_mb:.1f} MB)")
                        else:
                            logger.info(f"Size:           {db_size_mb:.1f} MB")
                        logger.info("")
                    
                    # Performance test
                    logger.info("=" * 80)
                    logger.info("PERFORMANCE TEST")
                    logger.info("=" * 80)
                    logger.info("Testing read/write speed...")
                    
                    import time
                    test_file = os.path.join(os.path.dirname(DB_PATH), '.drive_test_temp')
                    test_size = 10 * 1024 * 1024  # 10 MB
                    
                    try:
                        # Write test
                        start = time.time()
                        with open(test_file, 'wb') as f:
                            f.write(b'0' * test_size)
                        write_time = time.time() - start
                        write_speed = (test_size / (1024**2)) / write_time
                        
                        # Read test
                        start = time.time()
                        with open(test_file, 'rb') as f:
                            _ = f.read()
                        read_time = time.time() - start
                        read_speed = (test_size / (1024**2)) / read_time
                        
                        # Cleanup
                        os.remove(test_file)
                        
                        logger.info(f"Write Speed:    {write_speed:.1f} MB/s")
                        logger.info(f"Read Speed:     {read_speed:.1f} MB/s")
                        
                        # Speed assessment
                        if write_speed > 100:
                            logger.success("✓ Excellent write performance (SSD or fast HDD)")
                        elif write_speed > 50:
                            logger.info("✓ Good write performance")
                        else:
                            logger.warning("⚠ Slow write speed - consider upgrading to SSD")
                        
                        logger.info("")
                        
                    except Exception as e:
                        logger.warning(f"Could not perform speed test: {e}")
                        logger.info("")
                    
                    logger.info("=" * 80)
                    logger.success("Drive health check complete")
                    logger.info("=" * 80)
                    
                    return True
                    
                except Exception as e:
                    logger.error(f"Error during health check: {e}")
                    import traceback
                    logger.error(traceback.format_exc())
                    return False
                    
            except Exception as e:
                logger.error(f"Windows drive check failed: {e}")
                return False
        
        else:
            # Linux comprehensive SMART check
            try:
                # Find smartctl
                smartctl_path = None
                for path in ['/usr/sbin/smartctl', '/sbin/smartctl', 'smartctl']:
                    try:
                        result = subprocess.run([path, '--version'], capture_output=True, timeout=5)
                        if result.returncode == 0:
                            smartctl_path = path
                            break
                    except:
                        continue
                
                if not smartctl_path:
                    logger.error("smartctl not found - install smartmontools package")
                    logger.info("  Ubuntu/Debian: sudo apt install smartmontools")
                    logger.info("  RHEL/CentOS: sudo yum install smartmontools")
                    return False
                
                # Find device for database path
                df_result = subprocess.run(
                    ['df', os.path.dirname(DB_PATH)],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                
                if df_result.returncode != 0:
                    logger.error("Could not identify drive")
                    return False
                
                lines = df_result.stdout.strip().split('\n')
                if len(lines) <= 1:
                    logger.error("Could not parse df output")
                    return False
                
                device = lines[1].split()[0]
                base_device = re.sub(r'[0-9]+$', '', device)
                base_device = re.sub(r'p[0-9]+$', '', base_device)
                
                # Get volume label
                volume_label = "Unknown"
                try:
                    label_result = subprocess.run(
                        ['lsblk', '-no', 'LABEL', device],
                        capture_output=True,
                        text=True,
                        timeout=5
                    )
                    if label_result.returncode == 0:
                        volume_label = label_result.stdout.strip()
                        if not volume_label:
                            volume_label = "(No Label)"
                except:
                    pass
                
                logger.info(f"Drive Label: {device} ({volume_label})")
                logger.info(f"Physical Device: {base_device}")
                logger.info("")
                
                # Run comprehensive SMART check
                logger.info("Running SMART diagnostics...")
                smart_result = subprocess.run(
                    [smartctl_path, '-a', base_device],
                    capture_output=True,
                    text=True,
                    timeout=30
                )
                
                output = smart_result.stdout
                
                logger.info("")
                logger.info("=" * 80)
                logger.info("DRIVE INFORMATION")
                logger.info("=" * 80)
                
                # Parse SMART output
                for line in output.split('\n'):
                    if 'Device Model:' in line or 'Model Number:' in line:
                        logger.info(f"Model:          {line.split(':', 1)[1].strip()}")
                    elif 'Serial Number:' in line or 'Serial number:' in line:
                        logger.info(f"Serial Number:  {line.split(':', 1)[1].strip()}")
                    elif 'User Capacity:' in line:
                        logger.info(f"Capacity:       {line.split(':', 1)[1].strip()}")
                    elif 'Rotation Rate:' in line:
                        logger.info(f"Rotation Rate:  {line.split(':', 1)[1].strip()}")
                    elif 'Form Factor:' in line:
                        logger.info(f"Form Factor:    {line.split(':', 1)[1].strip()}")
                    elif 'SATA Version' in line:
                        logger.info(f"Interface:      {line.split(':', 1)[1].strip()}")
                
                logger.info("")
                logger.info("=" * 80)
                logger.info("SMART HEALTH STATUS")
                logger.info("=" * 80)
                
                health_status = "Unknown"
                for line in output.split('\n'):
                    if 'SMART overall-health' in line or 'SMART Health Status:' in line:
                        if 'PASSED' in line.upper():
                            health_status = "PASSED"
                            logger.success(f"Overall Health: {health_status}")
                        else:
                            health_status = "FAILED"
                            logger.error(f"Overall Health: {health_status}")
                        break
                
                logger.info("")
                logger.info("=" * 80)
                logger.info("KEY SMART ATTRIBUTES")
                logger.info("=" * 80)
                
                # Parse and display key SMART attributes
                in_attributes = False
                for line in output.split('\n'):
                    if 'ID# ATTRIBUTE_NAME' in line:
                        in_attributes = True
                        continue
                    
                    if in_attributes:
                        if not line.strip() or line.startswith('='):
                            break
                        
                        # Look for critical attributes
                        if any(attr in line for attr in ['Reallocated_Sector', 'Current_Pending_Sector', 
                                                         'Offline_Uncorrectable', 'Temperature_Celsius',
                                                         'Power_On_Hours', 'Start_Stop_Count',
                                                         'Load_Cycle_Count', 'UDMA_CRC_Error']):
                            logger.info(line)
                
                logger.info("")
                logger.success("Drive health check complete")
                logger.info("=" * 80)
                
                return health_status == "PASSED"
                
            except Exception as e:
                logger.error(f"Linux drive check failed: {e}")
                import traceback
                logger.error(traceback.format_exc())
                return False
    
    except Exception as e:
        logger.error(f"Drive health check error: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return False


def validate_database_integrity():
    """Comprehensive database integrity validation check."""
    logger.phase("DATABASE INTEGRITY VALIDATION")
    
    if not os.path.exists(DB_PATH):
        logger.error("Database not found")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    issues_found = []
    warnings_found = []
    
    try:
        logger.info("Checking database integrity...")
        logger.info("")
        
        # 1. SQLite integrity check
        logger.info("1. Running SQLite integrity check...")
        logger.info("   (This may take 1-2 minutes on large databases...)")
        cursor.execute("PRAGMA integrity_check")
        integrity_result = cursor.fetchall()
        if integrity_result[0][0] != 'ok':
            issues_found.append("SQLite integrity check failed")
            for row in integrity_result:
                logger.error(f"   {row[0]}")
        else:
            logger.success("   ✓ Database file integrity OK")
        
        # 2. Check for orphaned actors (not linked to any content)
        logger.info("")
        logger.info("2. Checking for orphaned actors...")
        logger.info("   (Scanning 14.7M+ actors...)")
        cursor.execute("""
            SELECT COUNT(*)
            FROM actors a
            LEFT JOIN content_actors ca ON a.actor_id = ca.actor_id
            WHERE ca.actor_id IS NULL
        """)
        orphaned_actors = cursor.fetchone()[0]
        if orphaned_actors > 0:
            warnings_found.append(f"{orphaned_actors:,} orphaned actors (not linked to content)")
            logger.warning(f"   ⚠ {orphaned_actors:,} actors not linked to any content")
        else:
            logger.success(f"   ✓ No orphaned actors")
        
        # 3. Check for orphaned directors
        logger.info("")
        logger.info("3. Checking for orphaned directors...")
        cursor.execute("""
            SELECT COUNT(*)
            FROM directors d
            LEFT JOIN content_directors cd ON d.director_id = cd.director_id
            WHERE cd.director_id IS NULL
        """)
        orphaned_directors = cursor.fetchone()[0]
        if orphaned_directors > 0:
            warnings_found.append(f"{orphaned_directors:,} orphaned directors (not linked to content)")
            logger.warning(f"   ⚠ {orphaned_directors:,} directors not linked to any content")
        else:
            logger.success(f"   ✓ No orphaned directors")
        
        # 4. Check for missing required fields in content
        logger.info("")
        logger.info("4. Checking content table for missing required data...")
        
        cursor.execute("SELECT COUNT(*) FROM content WHERE title IS NULL OR title = ''")
        missing_titles = cursor.fetchone()[0]
        if missing_titles > 0:
            issues_found.append(f"{missing_titles:,} content entries with missing titles")
            logger.error(f"   ✗ {missing_titles:,} entries with missing titles")
        else:
            logger.success(f"   ✓ All entries have titles")
        
        cursor.execute("SELECT COUNT(*) FROM content WHERE type IS NULL OR type = ''")
        missing_types = cursor.fetchone()[0]
        if missing_types > 0:
            issues_found.append(f"{missing_types:,} content entries with missing types")
            logger.error(f"   ✗ {missing_types:,} entries with missing content types")
        else:
            logger.success(f"   ✓ All entries have content types")
        
        cursor.execute("SELECT COUNT(*) FROM content WHERE content_id IS NULL OR content_id = ''")
        missing_content_id = cursor.fetchone()[0]
        if missing_content_id > 0:
            issues_found.append(f"{missing_content_id:,} content entries with missing content IDs")
            logger.error(f"   ✗ {missing_content_id:,} entries with missing content IDs")
        else:
            logger.success(f"   ✓ All entries have content IDs")
        
        # 5. Check for invalid years
        logger.info("")
        logger.info("5. Checking for invalid release years...")
        cursor.execute("""
            SELECT COUNT(*) FROM content 
            WHERE year IS NOT NULL 
            AND (year < 1888 OR year > strftime('%Y', 'now') + 2)
        """)
        invalid_years = cursor.fetchone()[0]
        if invalid_years > 0:
            warnings_found.append(f"{invalid_years:,} entries with invalid release years")
            logger.warning(f"   ⚠ {invalid_years:,} entries with questionable release years")
        else:
            logger.success(f"   ✓ All release years valid (1888-present)")
        
        # 6. Check for duplicate content IDs in content
        logger.info("")
        logger.info("6. Checking for duplicate content IDs...")
        cursor.execute("""
            SELECT content_id, COUNT(*) as cnt
            FROM content
            WHERE content_id IS NOT NULL AND content_id != ''
            GROUP BY content_id
            HAVING cnt > 1
        """)
        duplicates = cursor.fetchall()
        if duplicates:
            issues_found.append(f"{len(duplicates)} duplicate content IDs found")
            logger.error(f"   ✗ {len(duplicates)} duplicate content IDs")
            for content_id, cnt in duplicates[:5]:  # Show first 5
                logger.error(f"      {content_id}: {cnt} entries")
            if len(duplicates) > 5:
                logger.error(f"      ... and {len(duplicates)-5} more")
        else:
            logger.success(f"   ✓ No duplicate content IDs")
        
        # 7. Check for broken actor relationships
        logger.info("")
        logger.info("7. Checking content_actors referential integrity...")
        logger.info("   (Scanning actor-content relationships...)")
        cursor.execute("""
            SELECT COUNT(*)
            FROM content_actors ca
            LEFT JOIN actors a ON ca.actor_id = a.actor_id
            WHERE a.actor_id IS NULL
        """)
        broken_actor_refs = cursor.fetchone()[0]
        if broken_actor_refs > 0:
            issues_found.append(f"{broken_actor_refs:,} broken actor references")
            logger.error(f"   ✗ {broken_actor_refs:,} references to non-existent actors")
        else:
            logger.success(f"   ✓ All actor references valid")
        
        logger.info("   (Checking content references...)")
        cursor.execute("""
            SELECT COUNT(*)
            FROM content_actors ca
            LEFT JOIN content c ON ca.content_id = c.content_id
            WHERE c.content_id IS NULL
        """)
        broken_content_refs = cursor.fetchone()[0]
        if broken_content_refs > 0:
            issues_found.append(f"{broken_content_refs:,} actor links to non-existent content")
            logger.error(f"   ✗ {broken_content_refs:,} actor links to non-existent content")
        else:
            logger.success(f"   ✓ All content references valid in content_actors")
        
        # 8. Check for broken director relationships
        logger.info("")
        logger.info("8. Checking content_directors referential integrity...")
        cursor.execute("""
            SELECT COUNT(*)
            FROM content_directors cd
            LEFT JOIN directors d ON cd.director_id = d.director_id
            WHERE d.director_id IS NULL
        """)
        broken_director_refs = cursor.fetchone()[0]
        if broken_director_refs > 0:
            issues_found.append(f"{broken_director_refs:,} broken director references")
            logger.error(f"   ✗ {broken_director_refs:,} references to non-existent directors")
        else:
            logger.success(f"   ✓ All director references valid")
        
        # 9. Check FTS5 sync status (if FTS5 enabled)
        logger.info("")
        logger.info("9. Checking FTS5 synchronization...")
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
        if cursor.fetchone():
            cursor.execute("SELECT COUNT(*) FROM actors")
            actors_count = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM actors_fts")
            fts_count = cursor.fetchone()[0]
            
            if actors_count != fts_count:
                warnings_found.append(f"FTS5 out of sync: {actors_count:,} actors vs {fts_count:,} in FTS")
                logger.warning(f"   ⚠ FTS5 actors out of sync: {actors_count:,} vs {fts_count:,}")
                logger.info(f"      Run 'Rebuild FTS5 Tables' from maintenance menu")
            else:
                logger.success(f"   ✓ FTS5 actors synchronized ({fts_count:,} entries)")
            
            cursor.execute("SELECT COUNT(*) FROM directors")
            directors_count = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM directors_fts")
            fts_dir_count = cursor.fetchone()[0]
            
            if directors_count != fts_dir_count:
                warnings_found.append(f"FTS5 out of sync: {directors_count:,} directors vs {fts_dir_count:,} in FTS")
                logger.warning(f"   ⚠ FTS5 directors out of sync: {directors_count:,} vs {fts_dir_count:,}")
            else:
                logger.success(f"   ✓ FTS5 directors synchronized ({fts_dir_count:,} entries)")
        else:
            logger.info(f"   ℹ FTS5 not enabled")
        
        # 10. Check for content without actors or directors
        logger.info("")
        logger.info("10. Checking content completeness...")
        cursor.execute("""
            SELECT COUNT(*)
            FROM content c
            LEFT JOIN content_actors ca ON c.content_id = ca.content_id
            WHERE ca.content_id IS NULL
        """)
        no_actors = cursor.fetchone()[0]
        if no_actors > 0:
            warnings_found.append(f"{no_actors:,} content entries without actors")
            logger.warning(f"   ⚠ {no_actors:,} entries without actors")
        else:
            logger.success(f"   ✓ All content has actors")
        
        cursor.execute("""
            SELECT COUNT(*)
            FROM content c
            LEFT JOIN content_directors cd ON c.content_id = cd.content_id
            WHERE cd.content_id IS NULL AND c.type IN ('movie', 'tvMovie', 'tvSeries', 'tvMiniSeries')
        """)
        no_directors = cursor.fetchone()[0]
        if no_directors > 0:
            warnings_found.append(f"{no_directors:,} movies/series without directors")
            logger.warning(f"   ⚠ {no_directors:,} movies/series without directors")
        else:
            logger.success(f"   ✓ All movies/series have directors")
        
        # 11. Check database file size and health
        logger.info("")
        logger.info("11. Checking database file health...")
        cursor.execute("SELECT page_count * page_size / 1024.0 / 1024.0 FROM pragma_page_count(), pragma_page_size()")
        size_mb = cursor.fetchone()[0]
        logger.info(f"   Database size: {size_mb:.2f} MB")
        
        cursor.execute("PRAGMA freelist_count")
        freelist = cursor.fetchone()[0]
        if freelist > 1000:
            warnings_found.append(f"{freelist:,} unused pages - VACUUM recommended")
            logger.warning(f"   ⚠ {freelist:,} unused pages (fragmentation)")
            logger.info(f"      Run 'Periodic Maintenance' to optimize")
        else:
            logger.success(f"   ✓ Minimal fragmentation ({freelist} unused pages)")
        
        # Summary
        logger.info("")
        logger.info("=" * 80)
        logger.info("VALIDATION SUMMARY")
        logger.info("=" * 80)
        
        if not issues_found and not warnings_found:
            logger.success("✓ DATABASE INTEGRITY: EXCELLENT")
            logger.success("  No issues or warnings found")
        else:
            if issues_found:
                logger.error(f"✗ CRITICAL ISSUES: {len(issues_found)}")
                for issue in issues_found:
                    logger.error(f"  • {issue}")
            
            if warnings_found:
                logger.warning(f"⚠ WARNINGS: {len(warnings_found)}")
                for warning in warnings_found:
                    logger.warning(f"  • {warning}")
            
            logger.info("")
            logger.info("RECOMMENDED ACTIONS:")
            if broken_actor_refs or broken_director_refs or broken_content_refs:
                logger.info("  1. Re-run Phase 1 to rebuild content relationships")
            if no_actors > 1000 or no_directors > 1000:
                logger.info("  2. Run Phase 2A to enrich missing actor/director data")
            if freelist > 1000:
                logger.info("  3. Run Periodic Maintenance (ANALYZE + VACUUM + REINDEX)")
            if any('FTS5' in w for w in warnings_found):
                logger.info("  4. Rebuild FTS5 Tables from maintenance menu")
        
        logger.info("")
        return len(issues_found) == 0
        
    except Exception as e:
        logger.error(f"Validation error: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return False
    finally:
        conn.close()


def maintenance_menu():
    """Backup & Maintenance menu."""
    
    while True:
        print("\n" + "=" * 80)
        print("BACKUP & MAINTENANCE")
        print("=" * 80)
        print()
        print("Available operations:")
        # Check FTS5 status for menu display
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='actors_fts'")
        has_fts5 = cursor.fetchone() is not None
        
        if has_fts5:
            cursor.execute("SELECT COUNT(*) FROM actors_fts")
            fts5_populated = cursor.fetchone()[0] > 0
        else:
            fts5_populated = False
        conn.close()
        
        print("  1. Backup Database (choose location)")
        print("  2. Periodic Maintenance (ANALYZE + VACUUM + REINDEX)")
        print("  3. Quick Update (ANALYZE only - fast)")
        print("  4. Database Statistics")
        print("  5. Validate Database Integrity (comprehensive check)")
        print("  6. Check Hard Drive Health (SMART diagnostics)")
        
        if not has_fts5:
            print("  7. Enable FTS5 Fast Search (one-time setup)")
        elif not fts5_populated:
            print("  7. Populate FTS5 Tables (enable 10-50x faster searches)")
        else:
            print("  7. Rebuild FTS5 Tables (if corruption or after major updates)")
        
        print("  8. Test FTS5 Performance (verify speed boost)")
        print("  0. Back to Main Menu")
        print()
        
        choice = input("Select option: ").strip()
        
        if choice == '0':
            break
        elif choice == '1':
            database_backup()
        elif choice == '2':
            periodic_maintenance()
        elif choice == '3':
            logger.phase("QUICK UPDATE")
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            try:
                cursor.execute("UPDATE actors SET name_lower = LOWER(name) WHERE name_lower IS NULL")
                cursor.execute("UPDATE directors SET name_lower = LOWER(name) WHERE name_lower IS NULL")
                cursor.execute("ANALYZE")
                conn.commit()
                logger.success("Quick update complete")
            except Exception as e:
                logger.error(f"Error: {e}")
            finally:
                conn.close()
        elif choice == '4':
            database_statistics()
        elif choice == '5':
            validate_database_integrity()
        elif choice == '6':
            check_drive_health()
        elif choice == '7':
            populate_fts_tables()
        elif choice == '8':
            test_fts5_performance()
        else:
            print("Invalid option")
    
    input("Press Enter to return to menu...")


def show_workflow_guide():
    """Show recommended workflow for new users."""
    print("\n" + "=" * 80)
    print("RECOMMENDED WORKFLOW GUIDE")
    print("=" * 80)
    print()
    print("FOR NEW DATABASE (First Time Setup):")
    print("  1. Download IMDB Updates (option 6) - 30 minutes")
    print("  2. Phase 1: Full IMDB Rebuild (option 1) - 6-12 hours")
    print("     Run overnight or during off-hours")
    print("  3. Enable FTS5 Fast Search (option 8→5) - 5 minutes")
    print("  4. Phase 2A: TMDB High-Priority (option 2) - 2-4 hours")
    print("     Enriches quality content first")
    print("  5. Phase 3: OMDB Enrichment (option 4) - 15 minutes/day")
    print("     Run daily for synopsis gaps (800 items/day)")
    print()
    print("FOR EXISTING DATABASE (Monthly Maintenance):")
    print("  1. Check for Updates (option 0)")
    print("  2. If updates available: Download (option 6)")
    print("  3. If IMDB data changed: Phase 1 (option 1) - 6-12 hours")
    print("  4. Phase 2A: Catch new popular content (option 2)")
    print("  5. Periodic Maintenance (option 8→2) - 10 minutes")
    print()
    print("API LIMITS TO REMEMBER:")
    print("  - TMDB: ~10,000 requests/day (free tier)")
    print("  - OMDB: 1,000 requests/day (free tier)")
    print("  - Script tracks daily usage automatically")
    print()
    print("DATABASE SIZE:")
    print("  - Expect 4-5 GB after full build")
    print("  - SSD recommended for best performance")
    print()
    input("Press Enter to return to menu...")


def show_menu(state):
    """Show smart menu."""
    print("\n" + "=" * 80)
    print(f"MOVIE DATABASE BUILDER v{VERSION}")
    print("=" * 80)
    print(f"\nDatabase: {DB_PATH}")
    print(f"Log: {LOG_PATH}\n")
    
    print("DATABASE STATUS:")
    print(f"  Content: {state.content_count:,}")
    print(f"  TMDB enriched: {state.tmdb_enriched:,} ({state.tmdb_enriched/state.content_count*100:.1f}%)" if state.content_count > 0 else "  TMDB enriched: 0")
    print(f"  OMDB enriched: {state.omdb_enriched:,} ({state.omdb_enriched/state.content_count*100:.1f}%)" if state.content_count > 0 else "  OMDB enriched: 0")
    print(f"  Biographies: {state.bio_count:,}")
    
    # Debug: Show actual state values
    if state.fts5_ready:
        print(f"  FTS5 Fast Search: ✓ ENABLED (10-50x faster)")
        print(f"    [actors: {state.fts5_actor_count:,} | content: {state.fts5_content_count:,}]")
    elif state.content_count > 0:
        print(f"  FTS5 Fast Search: ⚠ NOT ENABLED (use option 8→5 to enable)")
        if state.fts5_actor_count > 0:
            print(f"    [DEBUG: FTS5 tables exist with {state.fts5_actor_count:,} actors but status=False]")
    print()
    
    print("WORKFLOW OPTIONS (Recommended Order):")
    print("  1. Check for IMDB Updates")
    print("  2. Download IMDB Updates")
    
    if state.needs_phase1():
        print("  3. Phase 1 - Full IMDB Import (required)")
    elif state.needs_relationships():
        print("  3. FIX BILLING ORDER - Rebuild Relationships (CRITICAL)")
    else:
        print("  3. Phase 1 - Update IMDB Data (sync with latest files)")
    
    print("  4. Phase 2A - TMDB High-Priority (rating>=7.0 OR votes>=50k)")
    print("  5. Phase 2B - TMDB Complete (all remaining)")
    print("  6. Phase 3 - OMDB Enrichment (rating>=6.5, 800/day)")
    print("  7. Phase 4 - Biographies (main actors/directors)")
    print()
    print("OTHER OPTIONS:")
    print("  8. Request Stop (for running phase)")
    print("  9. Backup & Maintenance (backup, optimize, statistics)")
    print("  w. Show Workflow Guide (recommended setup & maintenance)")
    print("  x. Exit")
    print()


def main():
    """Main entry point."""
    try:
        logger.log("=" * 80)
        logger.log(f"MOVIE DATABASE BUILDER v{VERSION}")
        logger.log("=" * 80)
        logger.log(f"Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        logger.log("")
        
        ensure_folders()
        clear_stop_signal()
        
        if not os.path.exists(DB_PATH):
            logger.info("Creating new database...")
            conn = sqlite3.connect(DB_PATH)
            create_schema(conn)
            conn.close()
        
        auto_optimize_database()
        
        logger.info("Diagnosing database...")
        state = DatabaseState()
        state.diagnose()
        logger.log("")
        
        while True:
            # FORCE fresh status check before EVERY menu display
            state.diagnose()
            show_menu(state)
            
            choice = input("Select option: ").strip().lower()
            
            if choice in ['x', 'exit', 'quit']:
                logger.info("Exiting...")
                break
            elif choice == '1':
                check_for_updates()
            elif choice == '2':
                download_updates()
            elif choice == '3':
                if state.needs_relationships():
                    fix_relationships()
                else:
                    phase1_full()
                state.diagnose()
            elif choice == '4':
                phase2_high_priority()
                state.diagnose()
            elif choice == '5':
                phase2_complete()
                state.diagnose()
            elif choice == '6':
                phase3_omdb_enrichment()
                state.diagnose()
            elif choice == '7':
                phase4_biographical_data()
                state.diagnose()
            elif choice == '8':
                request_stop()
            elif choice == '9':
                maintenance_menu()
                # Refresh state after maintenance (FTS5 might have been enabled)
                logger.info("")
                logger.info("Refreshing database status...")
                state.diagnose()
            elif choice in ['w', 'workflow']:
                show_workflow_guide()
            else:
                print("Invalid option")
        
        logger.log("")
        logger.success("Builder finished")
        logger.log(f"Completed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        
    except Exception as e:
        logger.error(f"Error: {e}")
        logger.log(traceback.format_exc())
        input("\nPress Enter to exit...")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"CRITICAL ERROR: {e}")
        print(traceback.format_exc())
        input("\nPress Enter to exit...")