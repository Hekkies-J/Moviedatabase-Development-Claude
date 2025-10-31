import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
import time
import threading
import logging
import sqlite3
import os
import subprocess
import sys
import queue
import re
import calendar
from typing import List, Dict, Any, Tuple, Optional
import requests  # PHASE 2: For TMDB API queries
import time as time_module  # PHASE 2: For rate limiting

# Setup logging with enhanced error reporting - use script directory
script_dir = os.path.dirname(os.path.abspath(__file__))
log_file = os.path.join(script_dir, 'gui.log')
logging.basicConfig(filename=log_file, level=logging.DEBUG,
                    format='%(asctime)s - %(levelname)s - [%(funcName)s] - %(message)s')

# Version
VERSION = "6.11-experimental"

# Global debug flag for verbose error reporting
VERBOSE_DEBUG = True

class CommandContext:
    """
    Track command history and context for smart display decisions.
    
    DYNAMIC DISPLAY BEHAVIOR:
    ========================
    
    The terminal intelligently decides whether to:
    - CLEAR: Start fresh display (unrelated commands, memory limits)
    - APPEND: Add new results below existing (related searches) 
    - UPDATE: Refresh existing display in-place (display flags, note operations, wishlist operations)
    
    UPDATE TRIGGERS:
    ---------------
    1. Display flag changes on same search:
       print/t*matrix        -> Shows Matrix movies
       print/t*matrix/c      -> UPDATES same display with complete cast
       print/t*matrix/c/s/n  -> UPDATES same display with cast+synopsis+notes
    
    2. Note operations on displayed content:
       [Matrix movies displayed with /n flag]
       add/note/t*matrix/y*1999/movies/* note     -> UPDATES display, adds note
       edit/note/t*matrix/y*1999/movies/1/* edit  -> UPDATES display, edits note  
       del/note/t*matrix/y*1999/movies/2          -> UPDATES display, removes note
    
    3. Wishlist/watchlist operations on displayed content:
       add/wishlist/t*matrix/y*1999/movies        -> UPDATES display, adds w* indicator
       add/watched/t*matrix/movies/y*1999         -> UPDATES display, adds watched* indicator
    
    4. Cumulative/refinement searches:
       print/a*keanu reeves  -> Shows Keanu movies
       print/a*keanu reeves/t*matrix -> UPDATES to show only Matrix with Keanu
    
    APPEND TRIGGERS:
    ---------------
    Related but different searches (relevance score >= 0.4):
       print/a*keanu reeves  -> Shows Keanu movies
       print/t*matrix        -> APPENDS Matrix movies below (related actor)
    
    CLEAR TRIGGERS:
    --------------
    - Unrelated searches (relevance score < 0.4)
    - Commands that aren't searches (help, stats, etc.)
    - Memory limits exceeded (800+ lines)
    - Explicit clear commands (cls)
    
    VISUAL CONFIRMATION:
    ===================
    Note/wishlist/watchlist operations provide visual confirmation through display updates:
    - Deleted notes disappear from the list in real-time
    - Added notes appear in the list immediately  
    - Edited notes show updated text and timestamp
    - Wishlist/watchlist status updates immediately with indicators
    - No separate confirmation messages needed
    """
    
    def __init__(self):
        self.previous_command = ""
        self.current_command = ""
        self.previous_filters = []
        self.current_filters = []
        self.previous_results_count = 0
        self.current_display_lines = 0
        self.displayed_content_ids = []  # Track IDs currently on screen
        self.last_scan_filter = None  # Track last scan/plex filter ('movie', 'series', or None)
        
    def update(self, command: str, filters: List[Dict[str, str]], results_count: int = 0):
        """Update command context."""
        self.previous_command = self.current_command
        self.previous_filters = self.current_filters.copy()
        self.previous_results_count = results_count
        
        self.current_command = command
        self.current_filters = filters.copy()
        
    def get_display_decision(self) -> str:
        """Determine display action: 'clear', 'append', or 'update'."""
        
        # FAST PATH: ID-based comparison for operations on displayed content
        if self.current_command.startswith(('del/wishlist/', 'del/watched/', 'edit/note/', 'del/note/', 'add/id*', 'del/id*')):
            if self.previous_command.startswith('print/'):
                # Check if we have displayed IDs to compare against
                if self.displayed_content_ids:
                    content_id = self._get_content_id_from_command(self.current_command)
                    if content_id and content_id in self.displayed_content_ids:
                        logging.debug(f'UPDATE: ID {content_id} found in displayed content')
                        return 'update'
        
        # Special case: Full wishlist/watched displays (no filters but should update)
        if self.current_command.startswith(('del/wishlist/', 'add/wishlist/')):
            if self.previous_command in ['print/wishlist', 'print/wishlist/movies', 'print/wishlist/series']:
                logging.debug('UPDATE: Wishlist operation on full display')
                return 'update'
        
        # Special case: Maintenance notes (different system, no content IDs)
        if self.current_command.startswith(('edit/note/maint/', 'del/note/maint/', 'add/note/maint/')):
            if self.previous_command.startswith('print/notes/maint'):
                logging.debug('UPDATE: Maintenance note operation')
                return 'update'
        
        # Special case: Plex ignore operations should update scan display
        if self.current_command.startswith('ignore/plex/'):
            if self.previous_command == 'scan/plex':
                logging.debug('UPDATE: Plex ignore operation on scan display')
                return 'update'
        
        # Special case: Plex mark operations should update scan display
        if self.current_command.startswith(('add/id*', 'add/plex/', 'del/id*', 'del/plex/')):
            if '/plex' in self.current_command and self.previous_command == 'scan/plex':
                logging.debug('UPDATE: Plex mark operation on scan display')
                return 'update'
        
        # Special case: Delete from ignore list should update ignore list display
        if self.current_command.startswith('del/plex/ignore/'):
            if self.previous_command == 'print/plex/ignore':
                logging.debug('UPDATE: Delete ignore operation on ignore list display')
                return 'update'
        
        if not self.previous_command or not self.current_command:
            return 'clear'
            
        # Handle note operations - they should update existing displays when related
        if self.current_command.startswith('add/note/') or self.current_command.startswith('edit/note/') or self.current_command.startswith('delete/note/'):
            if self.previous_command.startswith('print/'):
                # Note operation after a search - check if it relates to displayed content
                if self._is_note_operation_related():
                    logging.debug(f"UPDATE detected: note operation related to displayed content")
                    return 'update'
            return 'clear'  # Note operation not related to current display
        
        # Handle wishlist/watchlist operations - they should update existing displays when related
        if (self.current_command.startswith('add/wishlist/') or 
            self.current_command.startswith('del/wishlist/') or
            self.current_command.startswith('add/watched/') or
            self.current_command.startswith('del/watched/')):
            if self.previous_command.startswith('print/'):
                # Wishlist/watchlist operation after a search - check if it relates to displayed content
                if self._is_tracking_operation_related():
                    logging.debug(f"UPDATE detected: wishlist/watchlist operation related to displayed content")
                    return 'update'
            return 'clear'
            
        # If either command is not a search command, clear display
        if not (self.previous_command.startswith('print/') and self.current_command.startswith('print/')):
            return 'clear'
        
        # Get filter dictionaries (excluding display flags)
        prev_search_filters = {f['type']: f['value'] for f in self.previous_filters 
                              if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']}
        curr_search_filters = {f['type']: f['value'] for f in self.current_filters 
                              if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']}
        
        # Get display flags
        prev_display_flags = {f['value'] for f in self.previous_filters if f['value'] in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']}
        curr_display_flags = {f['value'] for f in self.current_filters if f['value'] in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']}
        
        # Check if search criteria are identical
        search_criteria_identical = prev_search_filters == curr_search_filters
        
        if search_criteria_identical:
            # Same search criteria - ANY display flag change should trigger UPDATE
            logging.debug(f"UPDATE detected: same search criteria, display flags changed from {prev_display_flags} to {curr_display_flags}")
            return 'update'
        
        # Check for cumulative search scenarios (expanding/refining existing search)
        if self._is_cumulative_search(prev_search_filters, curr_search_filters):
            logging.debug(f"UPDATE detected: cumulative search expansion/refinement")
            return 'update'
        
        # Calculate relevance score for append decision
        score = self._calculate_relevance_score(prev_search_filters, curr_search_filters)
        
        if score >= 0.4:
            logging.debug(f"APPEND detected: related search, relevance={score:.2f}")
            return 'append'
        else:
            logging.debug(f"CLEAR detected: unrelated search, relevance={score:.2f}")
            return 'clear'
    
    def _is_note_operation_related(self) -> bool:
        """Check if a note operation relates to content currently displayed."""
        try:
            # Parse the note operation to extract the content filters
            current_cmd = self.current_command
            
            # Extract filters from note command
            if '/note/' in current_cmd:
                if '/*' in current_cmd:
                    filter_part = current_cmd.split('/note/')[1].split('/*')[0]
                else:
                    # For delete operations that might not have /*
                    parts = current_cmd.split('/note/')[1].split('/')
                    filter_part = '/'.join(parts[:-1]) if parts[-1].isdigit() or parts[-1] == 'all' else '/'.join(parts)
                
                # Parse filters from note operation
                note_filters = self._parse_note_filters(filter_part)
                
                # Get previous search filters - check both previous AND current contexts
                # This handles the case where we're in a refresh cycle
                prev_search_filters = {}
                
                # Check current filters first (in case we're mid-refresh)
                for f in self.current_filters:
                    if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']:
                        prev_search_filters[f['type']] = f['value']
                
                # If current filters are empty or only display flags, use previous
                if not prev_search_filters:
                    for f in self.previous_filters:
                        if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']:
                            prev_search_filters[f['type']] = f['value']
                
                logging.debug(f"Note operation filters: {note_filters}")
                logging.debug(f"Displayed content filters: {prev_search_filters}")
                
                # Check if note filters match displayed content
                matches = 0
                total_note_filters = len(note_filters)
                
                for filter_type, filter_value in note_filters.items():
                    if filter_type in prev_search_filters:
                        if filter_type == 't':  # Title matching - be more flexible
                            if (filter_value.lower() in prev_search_filters[filter_type].lower() or 
                                prev_search_filters[filter_type].lower() in filter_value.lower()):
                                matches += 1
                                logging.debug(f"Note operation matches displayed content on title: {filter_value}")
                        elif filter_type == 'type':  # Type matching - handle plural forms
                            note_type = 'movie' if filter_value in ['movie', 'movies'] else 'series'
                            display_type = 'movie' if prev_search_filters[filter_type] in ['movie', 'movies'] else 'series'
                            if note_type == display_type:
                                matches += 1
                                logging.debug(f"Note operation matches displayed content on type: {filter_value}")
                        elif prev_search_filters[filter_type] == filter_value:
                            matches += 1
                            logging.debug(f"Note operation matches displayed content on {filter_type}: {filter_value}")
                
                # Consider it related if most filters match
                if total_note_filters > 0 and matches >= max(1, total_note_filters * 0.7):
                    logging.debug(f"Note operation is related: {matches}/{total_note_filters} filters match")
                    return True
                
            return False
            
        except Exception as e:
            logging.error(f"Error checking note operation relation: {e}")
            return False
    
    def _is_tracking_operation_related(self) -> bool:
        """Check if a wishlist/watchlist operation relates to content currently displayed."""
        try:
            current_cmd = self.current_command
            
            # CRITICAL: If previous command was a search, assume tracking op is related
            # This ensures visual feedback after wishlist/watchlist operations
            if not self.previous_command.startswith('print/'):
                return False
            
            # Extract filters from tracking command
            if '/wishlist/' in current_cmd:
                if '/*' in current_cmd:
                    filter_part = current_cmd.split('/wishlist/')[1].split('/*')[0]
                else:
                    filter_part = current_cmd.split('/wishlist/')[1]
            elif '/watched/' in current_cmd:
                # Handle ID-based and traditional formats
                if 'id*' in current_cmd:
                    # ID-based: extract just the ID filter
                    parts = current_cmd.split('/watched/')[1].split('/')
                    filter_part = parts[0]  # Should be id*tt123456
                elif '/movies/' in current_cmd:
                    parts = current_cmd.split('/watched/')[1].split('/movies/')
                    filter_part = parts[0] + '/movies'
                elif '/series/' in current_cmd:
                    parts = current_cmd.split('/watched/')[1].split('/series/')
                    filter_part = parts[0] + '/series'
                else:
                    return False
            else:
                return False
            
            # Parse filters from tracking operation
            tracking_filters = self._parse_note_filters(filter_part)
            
            # Get previous search filters
            prev_search_filters = {}
            for f in self.previous_filters:
                if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']:
                    prev_search_filters[f['type']] = f['value']
            
            logging.debug(f"Tracking operation filters: {tracking_filters}")
            logging.debug(f"Displayed content filters: {prev_search_filters}")
            
            # Check if tracking filters match displayed content
            matches = 0
            total_tracking_filters = len(tracking_filters)
            
            for filter_type, filter_value in tracking_filters.items():
                if filter_type in prev_search_filters:
                    if filter_type == 't':  # Title matching
                        if (filter_value.lower() in prev_search_filters[filter_type].lower() or 
                            prev_search_filters[filter_type].lower() in filter_value.lower()):
                            matches += 1
                    elif filter_type == 'type':  # Type matching
                        tracking_type = 'movie' if filter_value in ['movie', 'movies'] else 'series'
                        display_type = 'movie' if prev_search_filters[filter_type] in ['movie', 'movies'] else 'series'
                        if tracking_type == display_type:
                            matches += 1
                    elif prev_search_filters[filter_type] == filter_value:
                        matches += 1
            
            if total_tracking_filters > 0 and matches >= max(1, total_tracking_filters * 0.7):
                logging.debug(f"Tracking operation is related: {matches}/{total_tracking_filters} filters match")
                return True
            
            return False
            
        except Exception as e:
            logging.error(f"Error checking tracking operation relation: {e}")
            return False
    
    def _parse_note_filters(self, filter_part: str) -> Dict[str, str]:
        """Parse filters from note operation command."""
        filters = {}
        parts = filter_part.split('/')
        
        for part in parts:
            part = part.strip()
            if '*' in part:
                filter_code, search_term = part.split('*', 1)
                if filter_code.strip() and search_term.strip():
                    filters[filter_code.strip()] = search_term.strip()
            elif part in ['series', 'movies', 'movie']:
                actual_type = 'movie' if part in ['movie', 'movies'] else 'series'
                filters['type'] = actual_type
            elif part.startswith('id*'):
                _, id_val = part.split('*', 1)
                filters['id'] = id_val.strip()
        
        return filters
    
    def _is_cumulative_search(self, prev_filters: Dict[str, str], curr_filters: Dict[str, str]) -> bool:
        """Check if current search is a cumulative expansion/refinement of previous search."""
        try:
            # If one search is a subset of the other, it's cumulative
            prev_keys = set(prev_filters.keys())
            curr_keys = set(curr_filters.keys())
            
            # Case 1: Current search adds more filters to previous search
            if prev_keys.issubset(curr_keys):
                # Check if all previous filters match in current search
                for key in prev_keys:
                    if prev_filters[key] != curr_filters[key]:
                        return False
                logging.debug(f"Cumulative: current search adds filters {curr_keys - prev_keys}")
                return True
            
            # Case 2: Current search is a refinement of previous search
            if curr_keys.issubset(prev_keys):
                # Check if all current filters match in previous search
                for key in curr_keys:
                    if curr_filters[key] != prev_filters[key]:
                        return False
                logging.debug(f"Cumulative: current search refines by removing filters {prev_keys - curr_keys}")
                return True
            
            # Case 3: Similar searches with overlapping criteria (e.g., same title, different year)
            common_keys = prev_keys & curr_keys
            if len(common_keys) >= 1:  # At least one common filter
                matching_values = 0
                for key in common_keys:
                    if prev_filters[key] == curr_filters[key]:
                        matching_values += 1
                    elif key in ['t', 'a', 'd'] and (  # Partial matches for text fields
                        prev_filters[key].lower() in curr_filters[key].lower() or
                        curr_filters[key].lower() in prev_filters[key].lower()
                    ):
                        matching_values += 0.8
                
                # If most common filters match, consider it cumulative
                match_ratio = matching_values / len(common_keys)
                if match_ratio >= 0.7:
                    logging.debug(f"Cumulative: overlapping search with {match_ratio:.2f} match ratio")
                    return True
            
            return False
            
        except Exception as e:
            logging.error(f"Error checking cumulative search: {e}")
            return False
    
    def _calculate_relevance_score(self, prev_filters: Dict[str, str], curr_filters: Dict[str, str]) -> float:
        """Calculate relevance score between filter sets (0.0 to 1.0)."""
        if not prev_filters or not curr_filters:
            return 0.0
        
        score = 0.0
        common_filters = 0
        total_unique_filters = len(set(prev_filters.keys()) | set(curr_filters.keys()))
        
        if total_unique_filters == 0:
            return 0.0
            
        for filter_type, value in prev_filters.items():
            if filter_type in curr_filters:
                # Exact match
                if curr_filters[filter_type] == value:
                    common_filters += 1
                # Partial match for text-based filters
                elif filter_type in ['t', 'a', 'd'] and (
                    value.lower() in curr_filters[filter_type].lower() or 
                    curr_filters[filter_type].lower() in value.lower()
                ):
                    common_filters += 0.7
        
        score = common_filters / total_unique_filters
        return score


    def _get_content_id_from_command(self, command: str) -> Optional[str]:
        """
        Extract content ID from delete/edit commands.
        Handles both explicit id* and title/year lookup.
        """
        try:
            # Check for explicit ID
            if 'id*' in command:
                parts = command.split('/')
                for part in parts:
                    if part.startswith('id*'):
                        return part.split('*', 1)[1]
            
            # For title/year commands, we'd need database lookup
            # For now, return None and let filter-based matching handle it
            return None
            
        except Exception as e:
            logging.error(f'Error extracting content ID: {e}')
            return None

class DatabaseWorker:
    """Separate thread worker for database operations with progress reporting and wishlist/watchlist support."""
    
    def __init__(self, db_path: str, progress_queue: queue.Queue, result_queue: queue.Queue, last_search_base: Optional[str] = None, last_scan_filter: Optional[str] = None, season_comparison_cache: Optional[Dict] = None, gui_reference=None):
        self.db_path = db_path
        self.progress_queue = progress_queue
        self.result_queue = result_queue
        self.connection = None
        self.operation_count = 0
        self.stop_requested = False
        self._tables_checked = False  # Track if tables have been verified
        self.last_search_base = last_search_base  # Receive persisted base from GUI
        self.last_scan_filter = last_scan_filter  # Receive persisted scan filter from GUI
        self.season_comparison_cache = season_comparison_cache if season_comparison_cache else {}
        self.gui = gui_reference  # Reference to TerminalGUI for cache methods
        
    def connect(self):
        """Connect to database in worker thread and ensure all tables exist."""
        try:
            self.connection = sqlite3.connect(self.db_path)
            self.connection.row_factory = sqlite3.Row
            
            # PERFORMANCE BOOST - Memory settings
            cursor = self.connection.cursor()
            cursor.execute("PRAGMA cache_size = -64000")  # 64MB cache
            cursor.fetchone()  # Consume result to release cursor
            cursor.execute("PRAGMA temp_store = MEMORY")  # Temp tables in RAM
            cursor.fetchone()
            cursor.execute("PRAGMA mmap_size = 268435456")  # 256MB memory-mapped I/O
            cursor.fetchone()
            cursor.execute("PRAGMA journal_mode = WAL")  # Write-Ahead Logging for speed
            cursor.fetchone()
            
            # Ensure wishlist/watchlist tables exist on first connection
            if not self._tables_checked:
                if not self._ensure_wishlist_tables():
                    logging.error("Failed to create/verify wishlist tables")
                    return False
                self._tables_checked = True
            
            return True
        except Exception as e:
            logging.error(f"Worker database connection error: {e}")
            return False
    
    def _ensure_wishlist_tables(self):
        """Create wishlist/watchlist tables if they don't exist with extensive error logging."""
        try:
            if not self.connection:
                logging.error("No database connection available for table creation")
                return False
            
            cursor = self.connection.cursor()
            
            # Check if tables already exist with correct schema
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_wishlist'")
            wishlist_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_watched_movies'")
            watched_movies_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_watched_series'")
            watched_series_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_plex'")
            plex_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_investigate'")
            investigate_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='plex_config'")
            plex_config_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='plex_ignored'")
            plex_ignored_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='plex_scan_cache'")
            plex_scan_cache_exists = cursor.fetchone() is not None
            
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='plex_ignore_cache'")
            plex_ignore_cache_exists = cursor.fetchone() is not None
            
            if wishlist_exists and watched_movies_exists and watched_series_exists and plex_exists and investigate_exists and plex_config_exists and plex_ignored_exists and plex_scan_cache_exists and plex_ignore_cache_exists:
                logging.info("All wishlist/watchlist tables already exist")
            
            # Create user_plex table if needed
            if not plex_exists:
                logging.info("Creating user_plex table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS user_plex (
                        plex_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        content_id TEXT NOT NULL UNIQUE,
                        date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (content_id) REFERENCES content(content_id)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_plex_content ON user_plex(content_id)")
                logging.info("user_plex table created")
            
            # Create user_investigate table if needed
            if not investigate_exists:
                logging.info("Creating user_investigate table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS user_investigate (
                        investigate_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        content_id TEXT NOT NULL UNIQUE,
                        date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (content_id) REFERENCES content(content_id)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_investigate_content ON user_investigate(content_id)")
                logging.info("user_investigate table created")
            
            # Create plex_config table if needed
            if not plex_config_exists:
                logging.info("Creating plex_config table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS plex_config (
                        folder_label TEXT PRIMARY KEY,
                        folder_path TEXT NOT NULL,
                        last_scanned TEXT,
                        file_count INTEGER DEFAULT 0
                    )
                """)
                logging.info("plex_config table created")
            
            # Create plex_ignored table if needed
            if not plex_ignored_exists:
                logging.info("Creating plex_ignored table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS plex_ignored (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        year INTEGER,
                        date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(title, year)
                    )
                """)
                logging.info("plex_ignored table created")
            
            # Create plex_scan_cache table if needed (session-only, temporary)
            if not plex_scan_cache_exists:
                logging.info("Creating plex_scan_cache table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS plex_scan_cache (
                        number INTEGER PRIMARY KEY,
                        title TEXT NOT NULL,
                        year INTEGER,
                        type TEXT,
                        session_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                logging.info("plex_scan_cache table created")
            
            # Create plex_ignore_cache table if needed (session-only, temporary)
            if not plex_ignore_cache_exists:
                logging.info("Creating plex_ignore_cache table")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS plex_ignore_cache (
                        number INTEGER PRIMARY KEY,
                        title TEXT NOT NULL,
                        year INTEGER,
                        session_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                logging.info("plex_ignore_cache table created")
            
            # v5.3.32: Ensure maintenance_notes has title column (FIXED - fetch all before new query)
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='maintenance_notes'")
            maint_exists = cursor.fetchone() is not None
            
            if maint_exists:
                # CRITICAL: Fetch ALL results from PRAGMA before doing new queries
                cursor.execute("PRAGMA table_info(maintenance_notes)")
                columns = [row[1] for row in cursor.fetchall()]  # Fetch ALL immediately
                
                if 'title' not in columns:
                    logging.info("Adding title column to maintenance_notes")
                    cursor.execute("ALTER TABLE maintenance_notes ADD COLUMN title TEXT DEFAULT 'Title needed'")
                    cursor.execute("UPDATE maintenance_notes SET title = 'Title needed' WHERE title IS NULL OR title = ''")
                    self.connection.commit()
                    logging.info("Title column added successfully")
            
            logging.info("Wishlist/watchlist tables verification complete")
            self.connection.commit()
            return True
            
        except Exception as e:
            logging.error(f"Critical error in table verification: {e}")
            if VERBOSE_DEBUG:
                self.result_queue.put(("error", [f"Database table verification failed: {str(e)}"], []))
            return False
    
    def _is_shorthand_command(self, command: str) -> bool:
        """Check if command is a shorthand display flag command."""
        if not command.startswith('print/'):
            return False
        
        # Extract the part after print/
        suffix = command[6:]
        
        # Valid shorthand: just display flags, no content filters
        valid_flags = ['c', 's', 'n', 'bio', 'awards', 'locations']
        
        if not suffix:
            return False
        
        parts = suffix.split('/')
        
        # Check if all parts are valid display flags (no filters like t*, y*, etc.)
        for part in parts:
            if part not in valid_flags:
                return False
        
        return True
    
    def _expand_shorthand_command(self, command: str) -> str:
        """Expand shorthand command using last search base."""
        if not self._is_shorthand_command(command):
            return command
        
        if not self.last_search_base:
            # No previous search to base on
            return command
        
        # Extract display flags from shorthand
        flags = command[6:]  # Remove 'print/'
        
        # Combine base search with new display flags
        expanded = f"{self.last_search_base}/{flags}"
        
        logging.info(f"Expanded shorthand '{command}' to '{expanded}'")
        return expanded
    
    def _parse_user_date(self, date_str: str) -> Optional[str]:
        """
        Convert ddmmyyyy to yyyy-mm-dd for storage.
        
        Args:
            date_str: Date in ddmmyyyy format
            
        Returns:
            Date in yyyy-mm-dd format or None if invalid
        """
        try:
            if not date_str or len(date_str) != 8 or not date_str.isdigit():
                logging.error(f"Invalid date format: {date_str} (expected ddmmyyyy)")
                return None
            
            day = int(date_str[0:2])
            month = int(date_str[2:4])
            year = int(date_str[4:8])
            
            # Validate ranges
            if not (1 <= day <= 31):
                logging.error(f"Invalid day: {day}")
                return None
            if not (1 <= month <= 12):
                logging.error(f"Invalid month: {month}")
                return None
            if not (1900 <= year <= 2030):
                logging.error(f"Invalid year: {year}")
                return None
            
            # Check days in month (including leap year)
            max_day = calendar.monthrange(year, month)[1]
            if day > max_day:
                logging.error(f"Invalid day {day} for month {month}/{year}")
                return None
            
            # Return in yyyy-mm-dd format
            return f"{year:04d}-{month:02d}-{day:02d}"
            
        except Exception as e:
            logging.error(f"Error parsing date {date_str}: {e}")
            return None
    
    def _format_display_date(self, date_str: str) -> str:
        """
        Convert yyyy-mm-dd to dd/mm/yyyy for display.
        
        Args:
            date_str: Date in yyyy-mm-dd format
            
        Returns:
            Date in dd/mm/yyyy format
        """
        try:
            if not date_str:
                return "Unknown"
            
            # Handle both yyyy-mm-dd and yyyy-mm-dd HH:MM:SS formats
            date_part = date_str.split(' ')[0]
            parts = date_part.split('-')
            
            if len(parts) == 3:
                year, month, day = parts
                return f"{day}/{month}/{year}"
            else:
                return date_str  # Return as is if format unexpected
                
        except Exception as e:
            logging.error(f"Error formatting date {date_str}: {e}")
            return date_str
    
    def _progress_handler(self):
        """SQLite progress handler - reports to main thread via queue."""
        try:
            if self.stop_requested:
                return 1  # Abort SQL execution
                
            self.operation_count += 500
            
            # Determine stage based on operation count
            if self.operation_count < 2000:
                stage = "Reading indexes"
            elif self.operation_count < 8000:
                stage = "Processing joins"
            elif self.operation_count < 15000:
                stage = "Filtering results"
            else:
                stage = "Sorting data"
            
            progress_text = f"{stage}... {self.operation_count:,} ops"
            
            # Send progress to main thread
            try:
                self.progress_queue.put(("progress", progress_text), block=False)
            except queue.Full:
                pass  # Skip if queue is full
                
        except Exception as e:
            logging.error(f"Progress handler error: {e}")
        
        return 0  # Continue SQL execution
    
    def _validate_command_segment(self, command: str) -> Optional[str]:
        """
        Validate command segments to catch common typos and invalid commands.
        Returns error message if invalid, None if valid.
        """
        # Extract segments after 'print/'
        segments = command[6:].split('/')  # Skip 'print/'
        
        # Valid command keywords that might appear as first segment
        valid_commands = {
            'wishlist', 'watched', 'watching', 'watchnext', 'stats', 'specials',
            'inv', 'notes', 'imdb', 'tmdb'
        }
        
        # Valid filter prefixes (patterns like t*, a*, d*, etc.)
        valid_filter_patterns = {
            't*', 'a*', 'd*', 'g*', 'y*', 'ya*', 'r*', 'v*', 'id*', 
            'date*', 'priority*', 'rating*', 'vote*'
        }
        
        # Valid standalone filters and flags
        valid_standalone = {
            'c', 's', 'n', 'bio', 'awards', 'locations', 'e',
            'series', 'movie', 'movies', 'miniseries', 'tv_movie', 
            'special', 'short_series', 'short_film'
        }
        
        # Common typos and their corrections
        common_typos = {
            'watchlist': ['wishlist', 'watched'],
            'wischlist': ['wishlist'],
            'wishist': ['wishlist'],
            'wishlst': ['wishlist'],
            'watced': ['watched'],
            'wached': ['watched'],
            'whatched': ['watched'],
            'wathced': ['watched'],
            'whatchlist': ['wishlist', 'watched'],
        }
        
        # Check each segment
        for i, segment in enumerate(segments):
            segment = segment.strip()
            if not segment:
                continue
                
            # Check if segment contains a filter pattern (e.g., t*matrix)
            has_pattern = any(segment.startswith(pattern.rstrip('*')) for pattern in valid_filter_patterns)
            
            # Check if it's a valid standalone filter
            is_valid_standalone = segment in valid_standalone
            
            # Check if it's a valid command keyword (usually first segment)
            is_valid_command = segment in valid_commands
            
            # If none of the above, check for typos
            if not (has_pattern or is_valid_standalone or is_valid_command):
                # Check for common typos
                segment_lower = segment.lower()
                if segment_lower in common_typos:
                    suggestions = common_typos[segment_lower]
                    if len(suggestions) == 1:
                        return f"Error: Command '{segment}' not recognized. Did you mean '{suggestions[0]}'?"
                    else:
                        suggestion_str = ' or '.join(f"'{s}'" for s in suggestions)
                        return f"Error: Command '{segment}' not recognized. Did you mean {suggestion_str}?"
                
                # Check for segments that look like command keywords but aren't valid
                # (more than 3 chars, no wildcards, alphabetic)
                if len(segment) > 3 and segment.isalpha():
                    # Might be an invalid command - provide generic error
                    return f"Error: Command '{segment}' not recognized. Type 'help' for valid commands."
        
        return None  # No validation errors
    
    def execute_command(self, command: str):
        """Execute database command in worker thread with wishlist/watchlist support."""
        try:
            if VERBOSE_DEBUG:
                logging.info(f"="*50)
                logging.info(f"COMMAND START: {command}")
            
            # Expand shorthand commands (e.g., print/c expands to print/t*title/y*year/c)
            original_command = command
            command = self._expand_shorthand_command(command)
            if command != original_command:
                logging.info(f"Shorthand expanded: {original_command} -> {command}")
            
            if not self.connection:
                if not self.connect():
                    self.result_queue.put(("error", ["Database connection failed"], []))
                    return
            
            self.operation_count = 0
            self.stop_requested = False
            
            # Set progress handler
            self.connection.set_progress_handler(self._progress_handler, 500)
            
            # Send initial progress
            self.progress_queue.put(("progress", "Initializing search..."))
            
            # Update scan filter for return to GUI (will be passed back on next worker creation)
            if command == 'scan/plex':
                self.last_scan_filter = None
            elif command == 'scan/plex/movies':
                self.last_scan_filter = 'movie'
            elif command == 'scan/plex/series':
                self.last_scan_filter = 'series'
            
            # Process command with extensive error handling
            try:
                if command == 'help':
                    results = self._get_help_text()
                elif command.startswith('help/'):
                    # Extract category from help/[category]
                    category = command.split('/', 1)[1]
                    results = self._get_help_category(category)
                elif command == 'stats':
                    results = self._handle_stats()
                elif command == 'healthcheck':
                    results = self._handle_healthcheck()
                elif command == 'random':
                    results = self._handle_random()
                elif command == 'top10':
                    results = self._handle_top10()
                elif command == 'best':
                    results = self._handle_search('print/r*8.5')
                elif command == 'new':
                    results = self._handle_search('print/y*2020-2025')
                elif command == 'best/series':
                    results = self._handle_search('print/r*8.5/series')
                elif command == 'best/movies':
                    results = self._handle_search('print/r*8.5/movies')
                elif command == 'new/series':
                    results = self._handle_search('print/y*2020-2025/series')
                elif command == 'new/movies':
                    results = self._handle_search('print/y*2020-2025/movies')
                elif command == 'print/inv':
                    results = self._handle_view_investigate()
                elif command.startswith('print/notes/maint'):

                    results = self._handle_view_maintenance_notes(command)

                elif command.startswith('add/note/maint/'):

                    results = self._handle_add_maintenance_note(command)

                elif command.startswith('edit/note/maint/'):

                    results = self._handle_edit_maintenance_note(command)

                elif command.startswith('del/note/maint/'):

                    results = self._handle_delete_maintenance_note(command)

                elif command.startswith('export/notes/maint'):

                    results = self._handle_export_maintenance_notes(command)

                elif command.startswith('print/'):
                    # Check for special print commands first
                    if command == 'print/wishlist':
                        results = self._handle_view_wishlist(None)
                    elif command == 'print/wishlist/movies':
                        results = self._handle_view_wishlist(None, 'movie')
                    elif command == 'print/wishlist/series':
                        results = self._handle_view_wishlist(None, 'series')
                    elif command.startswith('print/wishlist/'):
                        # Extract priority filter if present
                        parts = command[15:].split('/')
                        priority = None
                        for part in parts:
                            if part.startswith('priority*'):
                                try:
                                    priority = int(part.split('*')[1])
                                except:
                                    pass
                        results = self._handle_view_wishlist(priority)
                    elif command == 'print/watched/movies':
                        results = self._handle_view_watched_movies()
                    elif command == 'print/watched/series':
                        results = self._handle_view_watched_series()
                    elif command == 'print/plex':
                        results = self._handle_view_plex()
                    elif command == 'print/plex/movies':
                        results = self._handle_view_plex('movie')
                    elif command == 'print/plex/series':
                        results = self._handle_view_plex('series')
                    elif command == 'print/plex/ignore':
                        results = self._handle_view_plex_ignore()
                    elif command == 'print/watching':
                        results = self._handle_view_currently_watching()
                    elif command == 'print/watchnext':
                        results = self._handle_view_watch_next()
                    elif command == 'print/stats/personal':
                        results = self._handle_personal_stats()
                    elif command == 'print/specials':
                        results = self._handle_specials_list()
                    elif command == 'print/special':
                        results = ["Error: Command 'print/special' not recognized. Did you mean 'print/specials'?"]
                    elif command.startswith('print/imdb/'):
                        results = self._handle_imdb_error()
                    elif command.startswith('print/tmdb/'):
                        results = self._handle_recommend(command)
                    else:
                        # Validate command before treating as search
                        validation_error = self._validate_command_segment(command)
                        if validation_error:
                            results = [validation_error]
                        else:
                            results = self._handle_search(command)
                elif command.startswith('add/note/'):
                    results = self._handle_add_note(command)
                elif command.startswith('edit/note/'):
                    results = self._handle_edit_note(command)
                elif command.startswith('delete/note/') or command.startswith('del/note/'):
                    if command.startswith('del/note/'):
                        command = 'delete/note/' + command[9:]
                    results = self._handle_delete_note(command)
                elif command.startswith('add/wishlist/'):
                    results = self._handle_add_wishlist(command)
                elif command.startswith('edit/wishlist/'):
                    results = self._handle_add_wishlist(command)  # Edit is same as add (updates existing)
                elif command.startswith('del/wishlist/'):
                    results = self._handle_remove_wishlist(command)
                elif command.startswith('add/watched/'):
                    results = self._handle_add_watched(command)
                elif command.startswith('del/watched/'):
                    results = self._handle_delete_watched(command)
                elif (command.startswith('add/') or command.startswith('edit/')) and '/plex' in command:
                    results = self._handle_add_plex(command)
                elif command.startswith('del/plex/ignore/'):
                    results = self._handle_delete_plex_ignore(command)
                elif command.startswith('del/') and '/plex' in command:
                    results = self._handle_delete_plex(command)
                elif (command.startswith('add/inv/') or command.startswith('edit/inv/') or (command.startswith('add/') and '/inv' in command) or (command.startswith('edit/') and '/inv' in command)) and 'id*' in command:
                    results = self._handle_add_investigate(command)
                elif (command.startswith('del/inv/') or (command.startswith('del/') and '/inv' in command)) and 'id*' in command:
                    results = self._handle_delete_investigate(command)
                elif command.startswith('add/') and '/dislike' in command:
                    results = self._handle_add_dislike(command)
                elif command.startswith('edit/') and '/dislike' in command:
                    results = self._handle_edit_dislike(command)
                elif command.startswith('del/') and '/dislike' in command:
                    results = self._handle_delete_dislike(command)
                elif command == 'scan/plex':
                    results = self._handle_scan_plex()
                elif command == 'scan/plex/movies':
                    results = self._handle_scan_plex(content_type_filter='movie')
                elif command == 'scan/plex/series':
                    results = self._handle_scan_plex(content_type_filter='series')
                elif command == 'config/plex':
                    results = self._handle_config_plex()
                elif command.startswith('ignore/plex/'):
                    results = self._handle_ignore_plex(command)
                elif command.startswith('unignore/plex/'):
                    results = self._handle_unignore_plex(command)
                else:
                    results = [f"Unknown command: {command}"]
            except Exception as cmd_error:
                logging.error(f"Command execution error: {cmd_error}")
                if VERBOSE_DEBUG:
                    results = [f"Command execution failed: {str(cmd_error)}", "Check log for details"]
                else:
                    results = [f"Error processing command: {str(cmd_error)}"]
            
            # Send completion with filters for relevance checking
            filters = []
            if command.startswith('print/'):
                search_part = command[6:]
                filters = self._parse_filters(search_part)
            elif command.startswith('add/note/') or command.startswith('add/wishlist/') or command.startswith('add/watched/'):
                # Extract filters for smart display relevance
                if '/*' in command:
                    filter_part = command.split('/*')[0].split('/', 2)[2]
                else:
                    filter_part = command.split('/', 2)[2]
                filters = self._parse_filters(filter_part)
            
            self.progress_queue.put(("progress", f"Processing {len(results)} results..."))
            self.result_queue.put(("success", results, filters, self.last_search_base, self.last_scan_filter))
            
            if VERBOSE_DEBUG:
                logging.info(f"COMMAND COMPLETE: {command}")
                logging.info(f"="*50)
            
        except Exception as e:
            logging.error(f"Worker command error: {e}")
            self.result_queue.put(("error", [f"Database error: {str(e)}"], []))
        finally:
            # Remove progress handler
            if self.connection:
                self.connection.set_progress_handler(None, 0)
    
    def stop(self):
        """Request worker to stop current operation."""
        self.stop_requested = True
    
    def _handle_healthcheck(self) -> List[str]:
        """Perform system health check to verify all components."""
        results = ["SYSTEM HEALTH CHECK", "=" * 50, ""]
        
        try:
            cursor = self.connection.cursor()
            
            # Check core tables
            core_tables = ['content', 'actors', 'directors', 'genres', 'user_notes']
            for table in core_tables:
                try:
                    cursor.execute(f"SELECT COUNT(*) FROM {table}")
                    count = cursor.fetchone()[0]
                    results.append(f"✓ Table {table}: {count:,} records")
                except Exception as e:
                    results.append(f"✗ Table {table}: ERROR - {e}")
            
            results.append("")
            
            # Check new wishlist/watchlist tables
            new_tables = ['user_wishlist', 'user_watched_movies', 'user_watched_series']
            for table in new_tables:
                try:
                    cursor.execute(f"SELECT COUNT(*) FROM {table}")
                    count = cursor.fetchone()[0]
                    results.append(f"✓ Table {table}: {count:,} records")
                except Exception as e:
                    results.append(f"✗ Table {table}: ERROR - {e}")
            
            results.append("")
            
            # Test date conversion
            test_date = "28092025"
            converted = self._parse_user_date(test_date)
            if converted == "2025-09-28":
                results.append(f"✓ Date conversion: {test_date} → {converted}")
            else:
                results.append(f"✗ Date conversion: FAILED")
            
            formatted = self._format_display_date(converted)
            if formatted == "28/09/2025":
                results.append(f"✓ Date formatting: {converted} → {formatted}")
            else:
                results.append(f"✗ Date formatting: FAILED")
            
            results.append("")
            results.append("Health check complete.")
            
        except Exception as e:
            results.append(f"Health check error: {e}")
        
        return results
    
    def _get_help_text(self) -> List[str]:
        """Return help menu with numbered categories."""
        return [
            "MOVIE DATABASE TERMINAL - HELP MENU",
            "",
            "Select a category for detailed information:",
            "",
            "1. BASIC COMMANDS",
            "2. QUICK COMMANDS", 
            "3. SEARCH COMMANDS",
            "4. PERSONAL TRACKING FEATURES",
            "5. NOTE MANAGEMENT",
            "6. DYNAMIC DISPLAY",
            "7. SHORTHAND COMMANDS (NEW!)",
            "8. TMDB API COMMANDS (NEW!)",
            "9. EXAMPLES",
            "10. MAINTENANCE NOTES",
            "11. PLEX COMMANDS",
            "",
            "Type: help/[number] (e.g., help/1)",
            "Type: help/all for complete reference",
        ]
    
    def _get_help_category(self, category: str) -> List[str]:
        """Return specific help category content."""
        
        if category == "all":
            return self._get_complete_help()
        
        categories = {
            "1": self._get_help_basic_commands(),
            "2": self._get_help_quick_commands(),
            "3": self._get_help_search_commands(),
            "4": self._get_help_tracking_features(),
            "5": self._get_help_note_management(),
            "6": self._get_help_dynamic_display(),
            "7": self._get_help_shorthand_commands(),
            "8": self._get_help_tmdb_commands(),
            "9": self._get_help_examples(),
            "10": self._get_help_maintenance_notes(),
            "11": self._get_help_plex_commands()
        }
        
        return categories.get(category, ["Invalid category. Use help to see menu."])
    
    def _get_help_basic_commands(self) -> List[str]:
        """Basic commands category"""
        return [
            "BASIC COMMANDS",
            "=" * 80,
            "",
            "help                    - Show this command reference", 
            "cls                     - Clear the terminal output",
            "x                       - Recall previous list from buffer",
            "min                     - Minimize window to taskbar",
            "exit                    - Exit the program",
            "healthcheck             - System health check (verify all components)",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_quick_commands(self) -> List[str]:
        """Quick commands category"""
        return [
            "QUICK COMMANDS",
            "=" * 80,
            "",
            "stats                   - Show database statistics",
            "random                  - Show a random highly-rated movie",
            "top10                   - Show top 10 highest-rated movies",
            "best                    - Show highly rated content (8.5+)",
            "best/series             - Show highly rated series only (8.5+)",
            "best/movies             - Show highly rated movies only (8.5+)",
            "new                     - Show recent content (2020+)",
            "new/series              - Show recent series only (2020+)",
            "new/movies              - Show recent movies only (2020+)",
            "print/specials          - Show high-rated TV movies, specials & short films",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_search_commands(self) -> List[str]:
        """Search commands category"""
        return [
            "SEARCH COMMANDS",
            "=" * 80,
            "",
            "print/[filter]*[input]  - Search database with filters",
            "",
            "Search Filters:",
            "t   - Title             Search movie/TV show titles",
            "a   - Actor             Search by actor name (smart disambiguation)",
            "d   - Director          Search by director name (auto name matching)", 
            "g   - Genre             Search by genre (Action, Drama, Comedy, Thriller,",
            "                        Horror, Romance, Adventure, Crime, Sci-Fi, Fantasy,",
            "                        Mystery, Biography, History, War, Western, Musical,",
            "                        Family, Animation, Documentary, Sport)",
            "y   - Year              Search by specific year or range (1990-2025)",
            "                        Range searches find any content within those years",
            "ya  - Year Actual       Search by exact series run (ya*2013-2022 matches",
            "                        series that ran specifically from 2013 to 2022)",
            "r   - Rating            Search by IMDb rating (e.g., r*9.0 for 9.0+)",
            "v   - Votes             Search by number of votes (e.g., v*100000)",
            "s   - Synopsis          Search in movie synopsis/plot OR show synopsis",
            "c   - Cast              Include complete cast (default shows 2 main actors)",
            "e   - English Only      Filter to show only English language content",
            "type- Content Type      Search by 'movie', 'series', 'miniseries', 'tv_movie',",
            "                        'special', 'short_series', or 'short_film'",
            "id  - Content ID        Direct access by IMDb ID (e.g., id*tt0133093)",
            "Display Flags:",
            "/s                      - Show synopsis in results",
            "/c                      - Show complete cast in results (default: 2 main actors)",
            "/n                      - Show notes in results",
            "/bio                    - Show actor/director biographies in results",
            "/awards                 - Show awards and nominations in results",
            "/locations              - Show filming locations in results",
            "",
            "Result Indicators:",
            "s*                      - Synopsis available (use /s to show)",
            "n*(count)               - Notes available (use /n to show)",
            "*Bio (after actor name) - Biography data available for actor (use /bio to show)",
            "aw*                     - Awards data available (use /awards to show)",
            "loc*                    - Location data available (use /locations to show)",
            "w*(priority)            - On wishlist (priority 1-10, default 5)",
            "watched*                - Content has been watched",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_tracking_features(self) -> List[str]:
        """Personal tracking features category"""
        return [
            "PERSONAL TRACKING FEATURES",
            "=" * 80,
            "",
            "INVESTIGATE MARKING (inv):",
            "--------------------",
            "Mark items with 🔍 emoji (white) to explore later:",
            "",
            "add/inv/id*[ID]           - Mark for investigation",
            "add/id*[ID]/inv           - Alternative format",
            "del/inv/id*[ID]           - Remove mark",
            "del/id*[ID]/inv           - Alternative format",
            "print/inv - View all marked items",
            "",
            "Examples:",
            "add/inv/id*tt0133093     - Mark The Matrix",
            "add/id*tt0133093/inv     - Same (shorthand)",
            "del/id*tt0133093/inv     - Remove mark",
            "",
            "WISHLIST MANAGEMENT:",
            "--------------------",
            "",
            "SMART FEATURES:",
            "• Categories: Movies and Series displayed separately with priorities",
            "• Auto-scan: Checks watched series for new seasons when viewing wishlist",
            "• Grace period: Completed items show once after final season marked",
            "• Protection: Cannot delete crossed-out completed items (edit only)",
            "• Auto-cleanup: Completed items removed on next wishlist view",
            "",
            "add/wishlist/t*title/y*year/type[/priority*N][/* notes]",
            "                        - Add to wishlist with optional priority (1-10) and notes",
            "del/wishlist/t*title/y*year/type",
            "                        - Delete from wishlist",
            "print/wishlist          - Show entire wishlist",
            "print/wishlist/movies   - Show only movies in wishlist",
            "print/wishlist/series   - Show only series in wishlist",
            "print/wishlist/priority*8",
            "                        - Show high priority items (8+)",
            "",
            "Examples:",
            "add/wishlist/t*inception/y*2010/movies",
            "add/wishlist/t*dark/y*2008/series/priority*9/* Must watch this series",
            "del/wishlist/t*inception/y*2010/movies",
            "",
            "MOVIE WATCHING TRACKING:",
            "------------------------",
            "add/watched/t*title/movies/y*year[/date*ddmmyyyy][/rating*N]",
            "                        - Mark movie as watched with optional date and rating",
            "del/watched/t*title/movies/y*year[/date*ddmmyyyy]",
            "                        - Delete watch record (all or specific date)",
            "",
            "ID-Based Movie Commands:",
            "add/watched/id*tt123456/date*13102025     - Add by ID with date",
            "del/watched/id*tt123456                  - Delete movie by ID",
            "print/watched/movies    - Show all watched movies",
            "",
            "Examples:",
            "add/watched/t*shawshank/movies/y*1994",
            "add/watched/t*shawshank/movies/y*1994/date*28092025/rating*10",
            "del/watched/t*shawshank/movies/y*1994",
            "",
            "SERIES WATCHING TRACKING:",
            "-------------------------",
            "add/watched/t*title/series/y*year/*season[/date*ddmmyyyy][/rating*N]",
            "                        - Track series seasons watched",
            "del/watched/t*title/series/y*year/*season",
            "                        - Delete season watch record",
            "del/watched/t*title/series/y*year/all",
            "",
            "ID-Based Series Commands:",
            "add/watched/id*tt123456/*2               - Add season 2 by ID",
            "add/watched/id*tt123456/*2/date*13102025 - Add season with date",
            "del/watched/id*tt123456/*2               - Delete season 2 by ID",
            "del/watched/id*tt123456/all              - Delete all seasons by ID",
            "                        - Delete all season records",
            "print/watched/series    - Show all watched series",
            "print/watching          - Currently watching series",
            "",
            "====================================================================================================",
            "PLEX COMMANDS:",
            "====================================================================================================",
            "",
            "SETUP & SCANNING:",
            "config/plex             - Configure Plex media folder (opens folder picker)",
            "scan/plex               - Scan Plex folders and compare with database",
            "                        • Shows numbered list for easy reference",
            "                        • Shows only mismatches (needs marking or missing)",
            "                        • Screen updates dynamically after ignore operations",
            "",
            "MARKING CONTENT ON PLEX:",
            "add/plex/t*title/y*year/movies   - Mark movie as on Plex",
            "add/plex/t*title/y*year/series   - Mark series as on Plex",
            "add/id*[ID]/plex                 - Mark content by ID (fastest)",
            "del/plex/t*title/y*year/movies   - Remove movie from Plex tracking",
            "del/plex/t*title/y*year/series   - Remove series from Plex tracking",
            "del/id*[ID]/plex                 - Remove by ID",
            "",
            "VIEWING PLEX CONTENT:",
            "print/plex              - Show all content marked as Plex",
            "print/plex/movies       - Show only movies on Plex",
            "print/plex/series       - Show only series on Plex",
            "",
            "IGNORE LIST MANAGEMENT:",
            "ignore/plex/NUMBER               - Quick ignore by number from scan",
            "ignore/plex/t*title/y*year       - Ignore by title/year (permanent)",
            "print/plex/ignore                - View ignore list (numbered)",
            "del/plex/ignore/NUMBER           - Remove from ignore by number",
            "del/plex/ignore/t*title/y*year   - Remove from ignore by title",
            "",
            "TYPICAL WORKFLOW:",
            "1. config/plex              → Set up media folder (first time only)",
            "2. scan/plex                → See what needs marking/ignoring",
            "3. ignore/plex/22           → Ignore item #22 (screen updates!)",
            "4. ignore/plex/45           → Ignore item #45 (screen updates!)",
            "5. add/id*tt1234567/plex    → Mark item in database",
            "6. scan/plex                → Verify everything is clean",
            "",
            "NOTES:",
            "• Ignore list is for content NOT in database (music videos, home movies, etc.)",
            "• Ignored items won't show warnings in future scans",
            "• Numbers are session-based but ignore list is permanent",
            "• Screen dynamically updates after ignore operations",
            "",
            "====================================================================================================",
            "Season format:",
            "/*1                     - Season 1",
            "/*1-3                   - Seasons 1 through 3",
            "",
            "Examples:",
            "add/watched/t*justified/series/y*2010/*1",
            "add/watched/t*justified/series/y*2010-2015/*1-3/date*28092025/rating*9",
            "del/watched/t*justified/series/y*2010/*2",
            "",
            "SPECIAL QUERIES:",
            "----------------",
            "print/watchnext         - Wishlist sorted by priority",
            "print/watching          - Currently watching series",
            "print/stats/personal    - Personal watching statistics",
            "",
            "DATE FORMAT:",
            "------------",
            "Input format: ddmmyyyy (e.g., 28092025 for September 28, 2025)",
            "Display format: dd/mm/yyyy (28/09/2025)",
            "",
            "TRACKING INDICATORS:",
            "--------------------",
            "w*(priority)     - On wishlist (priority shown if not default 5)",
            "watched*         - Content has been watched",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_note_management(self) -> List[str]:
        """Note management category"""
        return [
            "NOTE MANAGEMENT",
            "=" * 80,
            "",
            "Personal notes system for tracking your thoughts about movies/series:",
            "",
            "Viewing Notes:",
            "print/t*title/y*year/type/n",
            "                        - View notes inline with search results",
            "",
            "Adding Notes:",
            "add/note/t*title/y*year/type/* note text",
            "                        - Add note to specific content",
            "",
            "Editing Notes:",
            "edit/note/t*title/y*year/type/number/* new text",
            "                        - Edit specific note by number",
            "",
            "Deleting Notes:",
            "delete/note/t*title/y*year/type/number",
            "                        - Delete specific note",
            "delete/note/t*title/y*year/type/all",
            "                        - Delete all notes",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_dynamic_display(self) -> List[str]:
        """Dynamic display category"""
        return [
            "DYNAMIC DISPLAY",
            "=" * 80,
            "",
            "The terminal features intelligent dynamic display:",
            "",
            "• Related searches append to existing results",
            "• Display flag changes update existing entries in-place",
            "• Note/wishlist/watchlist operations update displayed content",
            "• Screen clears only for unrelated queries",
            "",
            "Examples:",
            "print/a*keanu reeves    → Shows Keanu Reeves movies",
            "print/a*keanu reeves/c  → Updates same results with complete cast",
            "add/wishlist/t*matrix/y*1999/movies → Updates Matrix display with w* indicator",
            "",
            "← Back to menu: help",
        ]
    
    def _get_help_shorthand_commands(self) -> List[str]:
        """Shorthand commands category (NEW!)"""
        return [
            "SHORTHAND COMMANDS (NEW!)",
            "=" * 80,
            "",
            "After displaying content, use shorthand to quickly change display flags:",
            "",
            "print/c                 - Show complete cast for last displayed content",
            "print/s                 - Show synopsis for last displayed content",
            "print/n                 - Show notes for last displayed content",
            "print/bio               - Show biographies for last displayed content",
            "print/awards            - Show awards for last displayed content",
            "print/locations         - Show filming locations for last displayed content",
            "",
            "Combine multiple flags:",
            "print/c/s               - Show cast + synopsis",
            "print/c/s/n             - Show cast + synopsis + notes",
            "print/bio/awards        - Show biographies + awards",
            "",
            "How it works:",
            "1. Search for content: print/t*the smashing machine/movies/2025",
            "2. Use shorthand: print/c (shows complete cast)",
            "3. Use shorthand: print/s (shows synopsis)",
            "4. Use shorthand: print/c/s/n (shows cast + synopsis + notes)",
            "",
            "The shorthand automatically expands to the full search command",
            "with your new display flags, providing instant visual updates!",
            "",
            "← Back to menu: help",
        ]
    def _get_help_maintenance_notes(self) -> List[str]:
        """Maintenance notes category"""
        return [
            "MAINTENANCE NOTES",
            "=" * 80,
            "",
            "Track development tasks, bugs, and improvements with priority system:",
            "",
            "VIEWING NOTES:",
            "print/notes/maint              - View all maintenance notes",
            "print/notes/maint/priority*N   - Filter by priority (0-9)",
            "",
            "ADDING NOTES:",
            "add/note/maint/title*[title]/*[note text][/priority*N]",
            "                               - Add new maintenance note (title REQUIRED, default priority=5)",
            "",
            "EDITING NOTES:",
            "edit/note/maint/id*N/line/N/* new text",
            "                               - Edit specific line in note",
            "edit/note/maint/id*N/append/* new text",
            "                               - Append text to note",
            "edit/note/maint/id*N/replace/* new text",
            "                               - Replace entire note",
            "edit/note/maint/id*N/priority*N",
            "                               - Change note priority (0-9)",
            "edit/note/maint/id*N/priority*N",
            "                               - Change note priority (0-9)",
            "",
            "DELETING NOTES:",
            "del/note/maint/id*N            - Delete maintenance note by ID",
            "",
            "EXPORTING NOTES:",
            "export/notes/maint             - Export all notes to text file",
            "",
            "PRIORITY SYSTEM:",
            "0 = COMPLETED                  - Finished tasks",
            "1 = IN PROGRESS                - Currently working on",
            "2 = TESTING                    - Ready for testing",
            "3-9 = IDLE                     - Backlog (lower = higher priority)",
            "",
            "EXAMPLES:",
            "add/note/maint/title*Database Fix/priority*1/* Fix database connection timeout",
            "add/note/maint/title*New Feature/* Add search feature (default priority 5)",
            "add/note/maint/title*Director Search/priority*3/* Add search by director feature",
            "edit/note/maint/id*5/title* Updated Task Title",
            "edit/note/maint/id*5/append/* Added error logging",
            "edit/note/maint/id*5/line/2/* Updated approach to use async",
            "edit/note/maint/id*5/priority*1   - Change to IN PROGRESS priority",
            "edit/note/maint/id*5/priority*1   - Change to IN PROGRESS priority",
            "del/note/maint/id*12",
            "print/notes/maint/priority*1   - Show only IN PROGRESS tasks",
            "",
            "← Back to menu: help",
        ]

    def _get_help_plex_commands(self) -> List[str]:
        """Plex commands category"""
        return [
            "PLEX COMMANDS",
            "=" * 80,
            "",
            "SETUP & SCANNING:",
            "config/plex             - Configure Plex media folder (opens folder picker)",
            "scan/plex               - Scan Plex folders and compare with database",
            "                        • Shows numbered list for easy reference",
            "                        • Shows only mismatches (needs marking or missing)",
            "                        • Screen updates dynamically after ignore operations",
            "                        • Smart 3-tier sorting: unmarked → unwatched → watched",
            "",
            "MARKING CONTENT ON PLEX:",
            "add/plex/t*title/y*year/movies   - Mark movie as on Plex",
            "add/plex/t*title/y*year/series   - Mark series as on Plex",
            "add/id*[ID]/plex                 - Mark content by ID (fastest)",
            "del/plex/t*title/y*year/movies   - Remove movie from Plex tracking",
            "del/plex/t*title/y*year/series   - Remove series from Plex tracking",
            "del/id*[ID]/plex                 - Remove by ID",
            "",
            "VIEWING PLEX CONTENT:",
            "print/plex              - Show all content marked as Plex",
            "print/plex/movies       - Show only movies on Plex",
            "print/plex/series       - Show only series on Plex",
            "",
            "IGNORE LIST MANAGEMENT:",
            "ignore/plex/NUMBER               - Quick ignore by number from scan",
            "ignore/plex/t*title/y*year       - Ignore by title/year (permanent)",
            "print/plex/ignore                - View ignore list (numbered)",
            "del/plex/ignore/NUMBER           - Remove from ignore by number",
            "del/plex/ignore/t*title/y*year   - Remove from ignore by title",
            "",
            "SCAN RESULT INDICATORS:",
            "⚠ NOT MARKED            - Item on server but not marked in database",
            "PLEX ✓                  - Item marked and found on server (unwatched)",
            "PLEX ✓ w*               - Item marked, on server, and watched",
            "",
            "TYPICAL WORKFLOW:",
            "1. config/plex              → Set up media folder (first time only)",
            "2. scan/plex                → See what needs marking/ignoring",
            "                              (unmarked items at top, watched at bottom)",
            "3. ignore/plex/22           → Ignore item #22 (screen updates!)",
            "4. ignore/plex/45           → Ignore item #45 (screen updates!)",
            "5. add/id*tt1234567/plex    → Mark item in database",
            "6. scan/plex                → Verify everything is clean",
            "",
            "NOTES:",
            "• Ignore list is for content NOT in database (music videos, home movies, etc.)",
            "• Ignored items won't show warnings in future scans",
            "• Numbers are session-based but ignore list is permanent",
            "• Screen dynamically updates after ignore operations",
            "• Scan sorts by: unmarked first → unwatched → watched (w*) last",
            "",
            "← Back to menu: help",
        ]


    
    def _get_help_tmdb_commands(self) -> List[str]:
        """TMDB API commands category (NEW!)"""
        return [
            "TMDB API COMMANDS (NEW!)",
            "=" * 80,
            "",
            "Query The Movie Database (TMDB) API for external content data:",
            "",
            "ACTOR SEARCH:",
            "print/tmdb/a*[name]          - Exact match actor search",
            "print/tmdb/a*[name]*         - Wildcard actor search",
            "",
            "TITLE SEARCH:",
            "print/tmdb/t*[title]         - Exact match title search",
            "print/tmdb/t*[title]*        - Wildcard title search",
            "",
            "SIMILAR CONTENT:",
            "print/tmdb/similar/t*[title][/filters]",
            "                             - Get similar content recommendations",
            "",
            "EXAMPLES:",
            "",
            "Actor Search:",
            "  print/tmdb/a*kate mulgrew  - Find exact match for Kate Mulgrew",
            "  print/tmdb/a*mulgrew*      - Find all actors with 'mulgrew' in name",
            "  print/tmdb/a*bruc willis   - Fuzzy matching (finds Bruce Willis)",
            "",
            "Title Search:",
            "  print/tmdb/t*justified     - Find exact match for Justified",
            "  print/tmdb/t*justified*    - Find all titles with 'justified'",
            "  print/tmdb/t*breaking*     - Find all titles with 'breaking'",
            "",
            "Similar Content:",
            "  print/tmdb/similar/t*justified",
            "  print/tmdb/similar/t*breaking bad/series",
            "  print/tmdb/similar/t*inception/movies/y*2010",
            "",
            "FEATURES:",
            "• Searches external TMDB database (requires internet)",
            "• Exact match: Case-insensitive exact name matching",
            "• Wildcard: Partial name matching with * operator",
            "• Fuzzy matching for actor names (handles typos)",
            "• Shows filmography, known roles, and popularity",
            "• Results formatted in standard display style",
            "",
            "NOTE:",
            "• TMDB results are external recommendations, not from local database",
            "• Use standard search (print/a* or print/t*) for local database",
            "• IMDb has no public API - TMDB is the recommended alternative",
            "",
            "← Back to menu: help",
        ]

    def _get_help_examples(self) -> List[str]:
        """Examples category"""
        return [
            "EXAMPLES",
            "=" * 80,
            "",
            "Basic searches:",
            "print/t*batman          - Search Batman movies",
            "print/t*batman/c/s      - Same movies with cast and synopsis",
            "print/a*smith           - List actors with 'smith' in name",
            "print/a*will smith/bio  - Will Smith movies with biography",
            "",
            "Shorthand usage:",
            "print/t*the smashing machine/movies/2025  - Search the movie",
            "print/c                 - Show complete cast (shorthand)",
            "print/s                 - Show synopsis (shorthand)",
            "print/c/s/n             - Show cast + synopsis + notes (shorthand)",
            "",
            "Personal tracking:",
            "add/wishlist/t*dune/y*2021/movies/priority*9/* Must see this",
            "add/watched/t*avatar/movies/y*2009/date*15032023/rating*8",
            "add/watched/t*breaking bad/series/y*2008/*1-3/rating*9",
            "print/wishlist/priority*7 - Show high priority wishlist items",
            "",
            "TMDB API searches:",
            "print/tmdb/a*kate mulgrew   - Search TMDB for actor",
            "print/tmdb/t*justified*     - Search TMDB for titles",
            "print/tmdb/similar/t*justified - Get similar content",
            "",
            "ID-based direct access:",
            "print/id*tt0133093      - Show content by ID",
            "add/note/id*tt0133093/* Quick note using ID",
            "add/wishlist/id*tt0133093/priority*8 - Add by ID",
            "",
            "← Back to menu: help",
        ]
    
    def _get_complete_help(self) -> List[str]:
        """Return complete help reference (original full version)"""
        return [
            "MOVIE DATABASE TERMINAL - COMMAND REFERENCE",
            "",
            "=" * 80,
            "BASIC COMMANDS",
            "=" * 80,
            "help                    - Show this command reference", 
            "cls                     - Clear the terminal output",
            "x                       - Recall previous list from buffer",
            "min                     - Minimize window to taskbar",
            "exit                    - Exit the program",
            "healthcheck             - System health check (verify all components)",
            "",
            "=" * 80,
            "QUICK COMMANDS",
            "=" * 80,
            "stats                   - Show database statistics",
            "random                  - Show a random highly-rated movie",
            "top10                   - Show top 10 highest-rated movies",
            "best                    - Show highly rated content (8.5+)",
            "best/series             - Show highly rated series only (8.5+)",
            "best/movies             - Show highly rated movies only (8.5+)",
            "new                     - Show recent content (2020+)",
            "new/series              - Show recent series only (2020+)",
            "new/movies              - Show recent movies only (2020+)",
            "print/specials          - Show high-rated TV movies, specials & short films",
            "",
            "=" * 80,
            "SEARCH COMMANDS",
            "=" * 80,
            "print/[filter]*[input]  - Search database with filters",
            "",
            "Search Filters:",
            "t   - Title             Search movie/TV show titles",
            "a   - Actor             Search by actor name (smart disambiguation)",
            "d   - Director          Search by director name (auto name matching)", 
            "g   - Genre             Search by genre (Action, Drama, Comedy, Thriller,",
            "                        Horror, Romance, Adventure, Crime, Sci-Fi, Fantasy,",
            "                        Mystery, Biography, History, War, Western, Musical,",
            "                        Family, Animation, Documentary, Sport)",
            "y   - Year              Search by specific year or range (1990-2025)",
            "                        Range searches find any content within those years",
            "ya  - Year Actual       Search by exact series run (ya*2013-2022 matches",
            "                        series that ran specifically from 2013 to 2022)",
            "r   - Rating            Search by IMDb rating (e.g., r*9.0 for 9.0+)",
            "v   - Votes             Search by number of votes (e.g., v*100000)",
            "s   - Synopsis          Search in movie synopsis/plot OR show synopsis",
            "c   - Cast              Include complete cast (default shows 2 main actors)",
            "e   - English Only      Filter to show only English language content",
            "type- Content Type      Search by 'movie' or 'series'",
            "type- Content Type      Search by 'movie', 'series', 'miniseries', 'tv_movie',",
            "                        'special', 'short_series', or 'short_film'",
            "id  - Content ID        Direct access by IMDb ID (e.g., id*tt0133093)",
            "/s                      - Show synopsis in results",
            "/c                      - Show complete cast in results (default: 2 main actors)",
            "/n                      - Show notes in results",
            "/bio                    - Show actor/director biographies in results",
            "/awards                 - Show awards and nominations in results",
            "/locations              - Show filming locations in results",
            "",
            "Result Indicators:",
            "s*                      - Synopsis available (use /s to show)",
            "n*(count)               - Notes available (use /n to show)",
            "*Bio (after actor name) - Biography data available for actor (use /bio to show)",
            "aw*                     - Awards data available (use /awards to show)",
            "loc*                    - Location data available (use /locations to show)",
            "w*(priority)            - On wishlist (priority 1-10, default 5)",
            "watched*                - Content has been watched",
            "",
            "=" * 80,
            "SHORTHAND COMMANDS (NEW!)",
            "=" * 80,
            "After displaying content, use shorthand to quickly change display flags:",
            "",
            "print/c                 - Show complete cast for last displayed content",
            "print/s                 - Show synopsis for last displayed content",
            "print/n                 - Show notes for last displayed content",
            "print/bio               - Show biographies for last displayed content",
            "print/awards            - Show awards for last displayed content",
            "print/locations         - Show filming locations for last displayed content",
            "",
            "Combine flags: print/c/s, print/c/s/n, print/bio/awards",
            "",
            "Example workflow:",
            "print/t*the smashing machine/movies/2025  - Search the movie",
            "print/c                                   - Show complete cast (shorthand)",
            "print/s                                   - Show synopsis (shorthand)",
            "print/c/s/n                               - Show all three (shorthand)",
            "",
            "=" * 80,
            "PERSONAL TRACKING FEATURES",
            "=" * 80,
            "",
            "WISHLIST MANAGEMENT:",
            "--------------------",
            "add/wishlist/t*title/y*year/type[/priority*N][/* notes]",
            "                        - Add to wishlist with optional priority (1-10) and notes",
            "del/wishlist/t*title/y*year/type",
            "                        - Delete from wishlist",
            "print/wishlist          - Show entire wishlist",
            "print/wishlist/priority*8",
            "                        - Show high priority items (8+)",
            "",
            "Examples:",
            "add/wishlist/t*inception/y*2010/movies",
            "add/wishlist/t*dark/y*2008/series/priority*9/* Must watch this series",
            "del/wishlist/t*inception/y*2010/movies",
            "",
            "MOVIE WATCHING TRACKING:",
            "------------------------",
            "add/watched/t*title/movies/y*year[/date*ddmmyyyy][/rating*N]",
            "                        - Mark movie as watched with optional date and rating",
            "del/watched/t*title/movies/y*year[/date*ddmmyyyy]",
            "                        - Delete watch record (all or specific date)",
            "print/watched/movies    - Show all watched movies",
            "",
            "Examples:",
            "add/watched/t*shawshank/movies/y*1994",
            "add/watched/t*shawshank/movies/y*1994/date*28092025/rating*10",
            "del/watched/t*shawshank/movies/y*1994",
            "",
            "SERIES WATCHING TRACKING:",
            "-------------------------",
            "add/watched/t*title/series/y*year/*season[/date*ddmmyyyy][/rating*N]",
            "                        - Track series seasons watched",
            "del/watched/t*title/series/y*year/*season",
            "                        - Delete season watch record",
            "del/watched/t*title/series/y*year/all",
            "                        - Delete all season records",
            "print/watched/series    - Show all watched series",
            "print/watching          - Currently watching series",
            "",
            "PLEX CONTENT TRACKING:",
            "----------------------",
            "add/plex/t*title/y*year/movies   - Add movie to Plex",
            "add/plex/t*title/y*year/series   - Add series to Plex",
            "del/plex/t*title/y*year/movies   - Remove movie from Plex",
            "del/plex/t*title/y*year/series   - Remove series from Plex",
            "print/plex              - Show all content on Plex",
            "print/plex/movies       - Show only movies on Plex",
            "print/plex/series       - Show only series on Plex",
            "",
            "Season format:",
            "/*1                     - Season 1",
            "/*1-3                   - Seasons 1 through 3",
            "",
            "Examples:",
            "add/watched/t*justified/series/y*2010/*1",
            "add/watched/t*justified/series/y*2010-2015/*1-3/date*28092025/rating*9",
            "del/watched/t*justified/series/y*2010/*2",
            "",
            "SPECIAL QUERIES:",
            "----------------",
            "print/watchnext         - Wishlist sorted by priority",
            "print/watching          - Currently watching series",
            "print/stats/personal    - Personal watching statistics",
            "",
            "DATE FORMAT:",
            "------------",
            "Input format: ddmmyyyy (e.g., 28092025 for September 28, 2025)",
            "Display format: dd/mm/yyyy (28/09/2025)",
            "",
            "TRACKING INDICATORS:",
            "--------------------",
            "w*(priority)     - On wishlist (priority shown if not default 5)",
            "watched*         - Content has been watched",
            "",
            "=" * 80,
            "TMDB API FEATURES",
            "=" * 80,
            "print/tmdb/similar/t*title[/filters]",
            "                        - Get similar content recommendations from TMDB",
            "",
            "Examples:",
            "print/tmdb/similar/t*justified",
            "print/tmdb/similar/t*breaking bad/series",
            "print/tmdb/similar/t*inception/movies/y*2010",
            "",
            "Note: TMDB results are external recommendations, not from your local database.",
            "      Use standard search commands to check if content exists in your collection.",
            "",
            "",
            "=" * 80,
            "NOTE MANAGEMENT",
            "=" * 80,
            "Personal notes system for tracking your thoughts about movies/series:",
            "",
            "Viewing Notes:",
            "print/t*title/y*year/type/n",
            "                        - View notes inline with search results",
            "",
            "Adding Notes:",
            "add/note/t*title/y*year/type/* note text",
            "                        - Add note to specific content",
            "",
            "Editing Notes:",
            "edit/note/t*title/y*year/type/number/* new text",
            "                        - Edit specific note by number",
            "",
            "Deleting Notes:",
            "delete/note/t*title/y*year/type/number",
            "                        - Delete specific note",
            "delete/note/t*title/y*year/type/all",
            "                        - Delete all notes",
            "",
            "=" * 80,
            "DYNAMIC DISPLAY",
            "=" * 80,
            "The terminal features intelligent dynamic display:",
            "",
            "• Related searches append to existing results",
            "• Display flag changes update existing entries in-place",
            "• Note/wishlist/watchlist operations update displayed content",
            "• Screen clears only for unrelated queries",
            "",
            "Examples:",
            "print/a*keanu reeves    → Shows Keanu Reeves movies",
            "print/a*keanu reeves/c  → Updates same results with complete cast",
            "add/wishlist/t*matrix/y*1999/movies → Updates Matrix display with w* indicator",
            "",
            "=" * 80,
            "EXAMPLES",
            "=" * 80,
            "print/t*batman          - Search Batman movies",
            "print/t*batman/c/s      - Same movies with cast and synopsis",
            "print/a*smith           - List actors with 'smith' in name",
            "print/a*will smith/bio  - Will Smith movies with biography",
            "print/c                 - Show cast for last displayed content (shorthand)",
            "print/s                 - Show synopsis for last displayed content (shorthand)",
            "add/wishlist/t*dune/y*2021/movies/priority*9/* Must see this",
            "add/watched/t*avatar/movies/y*2009/date*15032023/rating*8",
            "add/watched/t*breaking bad/series/y*2008/*1-3/rating*9",
            "print/wishlist/priority*7 - Show high priority wishlist items",
            "",
            "TMDB API searches:",
            "print/tmdb/a*kate mulgrew   - Search TMDB for actor",
            "print/tmdb/t*justified*     - Search TMDB for titles",
            "print/tmdb/similar/t*justified - Get similar content",
            "",
            "ID-based direct access:",
            "print/id*tt0133093      - Show content by ID",
            "add/note/id*tt0133093/* Quick note using ID",
            "add/wishlist/id*tt0133093/priority*8 - Add by ID",
        ]


    def _handle_stats(self) -> List[str]:
        """Handle stats command with wishlist/watchlist statistics."""
        try:
            cursor = self.connection.cursor()
            
            cursor.execute("SELECT COUNT(*) FROM content")
            total_content = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM content WHERE type = 'movie'")
            total_movies = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM content WHERE type = 'series'")  
            total_series = cursor.fetchone()[0]
            
            stats = [
                "DATABASE STATISTICS",
                "",
                f"Total Content: {total_content:,}",
                f"  Movies: {total_movies:,}",
                f"  TV Series: {total_series:,}",
                ""
            ]
            
            # Personal tracking statistics
            try:
                cursor.execute("SELECT COUNT(*) FROM user_wishlist")
                wishlist_count = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(DISTINCT content_id) FROM user_watched_movies")
                watched_movies = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(DISTINCT content_id) FROM user_watched_series")
                watched_series = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM user_notes")
                notes_count = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM user_investigate")
                investigate_count = cursor.fetchone()[0]
                
                stats.extend([
                    "Personal Tracking:",
                    f"  Wishlist Items: {wishlist_count:,}",
                    f"  Movies Watched: {watched_movies:,}",
                    f"  Series Tracked: {watched_series:,}",
                    f"  Personal Notes: {notes_count:,}",
                    f"  Marked for Investigation: {investigate_count:,}",
                    ""
                ])
            except Exception as e:
                logging.error(f"Error getting personal stats: {e}")
                stats.append("Personal Tracking: Not available")
            
            # Biography statistics
            try:
                cursor.execute("SELECT COUNT(*) FROM people_biography")
                total_bios = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM people_biography WHERE person_type = 'actor'")
                actor_bios = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM people_biography WHERE person_type = 'director'")
                director_bios = cursor.fetchone()[0]
                
                stats.extend([
                    f"Biography Data: {total_bios:,}",
                    f"  Actor Biographies: {actor_bios:,}",
                    f"  Director Biographies: {director_bios:,}",
                    ""
                ])
            except:
                stats.append("Biography Data: Not available")
            
            # Awards statistics
            try:
                cursor.execute("SELECT COUNT(*) FROM awards")
                total_awards = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM awards WHERE won = 1")
                total_wins = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(*) FROM awards WHERE won = 0")
                total_nominations = cursor.fetchone()[0]
                
                stats.extend([
                    f"Awards Data: {total_awards:,}",
                    f"  Wins: {total_wins:,}",
                    f"  Nominations: {total_nominations:,}",
                    ""
                ])
            except:
                stats.append("Awards Data: Not available")
            
            # Locations statistics
            try:
                cursor.execute("SELECT COUNT(*) FROM filming_locations")
                total_locations = cursor.fetchone()[0]
                
                cursor.execute("SELECT COUNT(DISTINCT content_id) FROM filming_locations")
                content_with_locations = cursor.fetchone()[0]
                
                stats.extend([
                    f"Filming Locations: {total_locations:,}",
                    f"  Content with Locations: {content_with_locations:,}",
                ])
            except:
                stats.append("Filming Locations: Not available")
            
            return stats
        except Exception as e:
            logging.error(f"Error getting statistics: {e}")
            return [f"Error getting statistics: {str(e)}"]
    
    def _handle_random(self) -> List[str]:
        """Handle random command."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT DISTINCT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons, c.runtime, c.rating, c.votes, c.synopsis
                FROM content c
                WHERE c.rating >= 7.5 AND c.votes >= 10000
                ORDER BY RANDOM()
                LIMIT 1
            ''')
            
            result = cursor.fetchone()
            if result:
                output = ["RANDOM PICK:", ""]
                output.extend(self._format_movie_result(result))
                return output
            else:
                return ["No highly-rated content found for random selection."]
        except Exception as e:
            return [f"Error getting random movie: {str(e)}"]
    
    def _handle_top10(self) -> List[str]:
        """Handle top10 command."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT DISTINCT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons, c.runtime, c.rating, c.votes, c.synopsis
                FROM content c
                WHERE c.rating IS NOT NULL AND c.votes >= 25000
                ORDER BY c.rating DESC, c.votes DESC
                LIMIT 10
            ''')
            
            results = cursor.fetchall()
            if results:
                output = ["TOP 10 HIGHEST RATED:", ""]
                for movie in results:
                    output.extend(self._format_movie_result(movie))
                return output
            else:
                return ["No top-rated content found."]
        except Exception as e:
            return [f"Error getting top 10: {str(e)}"]
    
    def _check_display_flags(self, filters: List[Dict[str, str]]) -> tuple:
        """Extract display flags from filters - centralized logic."""
        show_synopsis = False
        show_complete_cast = False
        show_notes = False
        show_bio = False
        show_awards = False
        show_locations = False
        
        for filter_item in filters:
            if filter_item['type'] == 's' and filter_item['value'] == 'show_synopsis':
                show_synopsis = True
            elif filter_item['type'] == 'c' and filter_item['value'] == 'show_cast':
                show_complete_cast = True
            elif filter_item['type'] == 'n' and filter_item['value'] == 'show_notes':
                show_notes = True
            elif filter_item['type'] == 'bio' and filter_item['value'] == 'show_bio':
                show_bio = True
            elif filter_item['type'] == 'awards' and filter_item['value'] == 'show_awards':
                show_awards = True
            elif filter_item['type'] == 'locations' and filter_item['value'] == 'show_locations':
                show_locations = True
        
        logging.debug(f"Display flags detected: synopsis={show_synopsis}, complete_cast={show_complete_cast}, notes={show_notes}, bio={show_bio}, awards={show_awards}, locations={show_locations}")
        return show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations
    
    def _handle_search(self, command: str) -> List[str]:
        """Handle search commands with actor disambiguation."""
        try:
            search_part = command[6:]
            filters = self._parse_filters(search_part)
            
            if not filters:
                return ["Invalid search format. Use: print/[filter]*[search_term]"]
            
            # Check for actor search that might need disambiguation
            actor_search_filter = None
            for filter_item in filters:
                if filter_item['type'] == 'a':
                    actor_search_filter = filter_item
                    break
            
            if actor_search_filter:
                output = self._handle_actor_search_with_disambiguation(actor_search_filter, filters)
                
                # Store base search command for shorthand expansion
                self._store_base_search_command(filters)
                
                return output
            
            # Regular search for non-actor queries
            searched_actor = None
            show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations = self._check_display_flags(filters)
            
            results = self._search_database(filters)
            
            if not results:
                return ["No results found for your search criteria."]
            
            # Format results without header for dynamic updates
            output = []
            for movie in results:
                output.extend(self._format_movie_result(movie, searched_actor, show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations))
            
            # Store base search command for shorthand expansion
            self._store_base_search_command(filters)
            
            return output
            
        except Exception as e:
            logging.error(f"Error in search command: {e}")
            return [f"Error processing search: {str(e)}"]
    
    def _store_base_search_command(self, filters: List[Dict[str, str]]):
        """Store base search command (without display flags) for shorthand expansion."""
        try:
            # Extract base filters (exclude display flags)
            base_filters = []
            for f in filters:
                if f['value'] not in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']:
                    base_filters.append(f)
            
            if base_filters:
                # Reconstruct base command from filters
                self.last_search_base = 'print'
                for f in base_filters:
                    if f['type'] == 'type':
                        self.last_search_base += f"/{f['value']}"
                    elif f['value'] == 'english_only':
                        self.last_search_base += '/e'
                    else:
                        self.last_search_base += f"/{f['type']}*{f['value']}"
                
                logging.debug(f"Stored base search command: {self.last_search_base}")
                return self.last_search_base  # Return for GUI to store
        except Exception as e:
            logging.error(f"Error storing base search command: {e}")
    
    def _handle_actor_search_with_disambiguation(self, actor_filter: Dict[str, str], all_filters: List[Dict[str, str]]) -> List[str]:
        """Handle actor search with name disambiguation."""
        try:
            search_term = actor_filter['value']
            
            # Get all matching actor names
            matching_actors = self._get_matching_actors(search_term)
            
            if not matching_actors:
                return [f"No actors found matching '{search_term}'."]
            
            # If only one actor matches, proceed directly with the search
            if len(matching_actors) == 1:
                actor_name = matching_actors[0]['name']
                return self._search_movies_for_specific_actor(actor_name, all_filters, search_term)
            
            # Check if search term is specific enough (contains space or 8+ chars)
            # This suggests they're looking for a specific actor
            if ' ' in search_term or len(search_term) >= 8:
                # Proceed with regular search showing all movies
                show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations = self._check_display_flags(all_filters)
                
                results = self._search_database(all_filters)
                
                if not results:
                    return [f"No movies/series found for actors matching '{search_term}'."]
                
                # Format results without header for dynamic updates
                output = []
                for movie in results:
                    output.extend(self._format_movie_result(movie, search_term, show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations))
                
                return output
            
            # Multiple actors found with short search term - show selection list
            output = [
                f"Found {len(matching_actors)} actors matching '{search_term}':",
                "",
                "Select an actor by using their full name:",
                ""
            ]
            
            for i, actor in enumerate(matching_actors, 1):
                movie_count = actor['movie_count']
                output.append(f"{i:2}. {actor['name']} ({movie_count} movies/series)")
            
            output.extend([
                "",
                f"Example: print/a*{matching_actors[0]['name']}",
                "Or refine your search with more specific terms."
            ])
            
            return output
            
        except Exception as e:
            logging.error(f"Error in actor disambiguation: {e}")
            return [f"Error processing actor search: {str(e)}"]
    
    def _get_matching_actors(self, search_term: str) -> List[Dict[str, Any]]:
        """Get all actors matching the search term with their movie counts (FTS5)."""
        try:
            cursor = self.connection.cursor()
            
            # Use FTS5 - instant search
            cursor.execute('''
                SELECT af.actor_id, af.name, COUNT(ca.content_id) as movie_count
                FROM actors_fts af
                JOIN content_actors ca ON af.actor_id = ca.actor_id
                WHERE af.name MATCH ?
                GROUP BY af.actor_id, af.name
                ORDER BY movie_count DESC, af.name
            ''', (search_term,))
            
            results = cursor.fetchall()
            
            # Store results for later use in selection
            matching_actors = []
            for row in results:
                matching_actors.append({
                    'actor_id': row['actor_id'],
                    'name': row['name'],
                    'movie_count': row['movie_count']
                })
            
            return matching_actors
            
        except Exception as e:
            logging.error(f"Error getting matching actors: {e}")
            return []
    
    def _search_movies_for_specific_actor(self, actor_name: str, additional_filters: List[Dict[str, str]], search_term: str = None) -> List[str]:
        """Search movies for a specific actor name with additional filters."""
        try:
            # Create filter list with specific actor name
            filters = [{'type': 'a', 'value': actor_name}]
            filters.extend([f for f in additional_filters if f['type'] != 'a'])
            
            # Check for synopsis, cast, notes, bio, awards, locations flags using centralized logic
            show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations = self._check_display_flags(additional_filters)
            
            results = self._search_database(filters)
            
            if not results:
                return [f"No movies/series found for {actor_name} with your search criteria."]
            
            # Format results without header for dynamic updates
            output = []
            for movie in results:
                output.extend(self._format_movie_result(movie, search_term or actor_name, show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations))
            
            return output
            
        except Exception as e:
            logging.error(f"Error searching movies for actor: {e}")
            return [f"Error searching movies for {actor_name}: {str(e)}"]
    
    def _parse_filters(self, search_part: str) -> List[Dict[str, str]]:
        """Parse filter commands from search string."""
        filters = []
        parts = search_part.split('/')
        
        for part in parts:
            part = part.strip()
            if part == 'c':
                # Cast flag - show complete cast
                filters.append({
                    'type': 'c',
                    'value': 'show_cast'
                })
                logging.debug("Parsed cast display flag")
            elif part == 's':
                # Synopsis flag - show synopsis in results
                filters.append({
                    'type': 's',
                    'value': 'show_synopsis'
                })
                logging.debug("Parsed synopsis display flag")
            elif part == 'n':
                # Notes flag - show notes in results
                filters.append({
                    'type': 'n',
                    'value': 'show_notes'
                })
                logging.debug("Parsed notes display flag")
            elif part == 'bio':
                # Biography flag - show actor/director biographies
                filters.append({
                    'type': 'bio',
                    'value': 'show_bio'
                })
                logging.debug("Parsed biography display flag")
            elif part == 'awards':
                # Awards flag - show awards and nominations
                filters.append({
                    'type': 'awards',
                    'value': 'show_awards'
                })
                logging.debug("Parsed awards display flag")
            elif part == 'locations':
                # Locations flag - show filming locations
                filters.append({
                    'type': 'locations',
                    'value': 'show_locations'
                })
                logging.debug("Parsed locations display flag")
            elif part == 'e':
                # English only flag - filter non-English titles
                filters.append({
                    'type': 'e',
                    'value': 'english_only'
                })
                logging.debug("Parsed English-only filter flag")
            elif part == 'series':
                # Series filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'series'
                })
            elif part in ['movie', 'movies']:
                # Movie filter shorthand (accept both singular and plural)
                filters.append({
                    'type': 'type', 
                    'value': 'movie'
                })
            elif part == 'miniseries':
                # Miniseries filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'miniseries'
                })
            elif part == 'tv_movie':
                # TV Movie filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'tv_movie'
                })
            elif part == 'special':
                # Special filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'special'
                })
            elif part == 'short_series':
                # Short Series filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'short_series'
                })
            elif part == 'short_film':
                # Short Film filter shorthand
                filters.append({
                    'type': 'type',
                    'value': 'short_film'
                })
            elif part.startswith('priority'):
                # Priority filter for wishlist
                if '*' in part:
                    _, priority_val = part.split('*', 1)
                    filters.append({
                        'type': 'priority',
                        'value': priority_val.strip()
                    })
            elif part.startswith('date'):
                # Date filter (date*ddmmyyyy format)
                if '*' in part:
                    _, date_val = part.split('*', 1)
                    filters.append({
                        'type': 'date',
                        'value': date_val.strip()
                    })
            elif part.startswith('rating'):
                # Personal rating filter
                if '*' in part:
                    _, rating_val = part.split('*', 1)
                    filters.append({
                        'type': 'personal_rating',
                        'value': rating_val.strip()
                    })
            elif part.startswith('vote*'):
                # Vote filter with explicit 'vote' keyword (alias for 'v')
                _, vote_val = part.split('*', 1)
                filters.append({
                    'type': 'v',  # Map to 'v' internally
                    'value': vote_val.strip()
                })
            elif part.startswith('id*'):
                # ID filter for direct access
                _, id_val = part.split('*', 1)
                filters.append({
                    'type': 'id',
                    'value': id_val.strip()
                })
            elif '*' in part:
                filter_code, search_term = part.split('*', 1)
                if filter_code.strip() and search_term.strip():
                    filters.append({
                        'type': filter_code.strip(),
                        'value': search_term.strip()
                    })
        
        logging.debug(f"Parsed filters: {filters}")
        return filters
    
    def _search_database(self, filters: List[Dict[str, str]]) -> List[sqlite3.Row]:
        """Search database with given filters."""
        cursor = self.connection.cursor()
        
        query = """
            SELECT DISTINCT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons, c.runtime, c.rating, c.votes, c.synopsis
            FROM content c
        """
        
        joins = []
        conditions = []
        params = []
        
        for filter_item in filters:
            filter_type = filter_item['type']
            filter_value = filter_item['value']
            
            # Skip display flags - they don't affect the database query
            if filter_value in ['show_cast', 'show_synopsis', 'show_notes', 'show_bio', 'show_awards', 'show_locations']:
                continue
            
            # Handle ID filter - direct content lookup
            if filter_type == 'id':
                conditions.append("c.content_id = ?")
                params.append(filter_value)
                # Don't continue - allow quality filter to be applied
            
            # Handle English-only filter
            if filter_type == 'e' and filter_value == 'english_only':
                conditions.append("(LOWER(c.language) LIKE '%english%' OR LOWER(c.language) LIKE 'en%')")
                # Don't continue - allow other filters to be processed
            
            if filter_type == 't':  # Title (FTS5)
                conditions.append("c.content_id IN (SELECT content_id FROM content_fts WHERE title MATCH ?)")
                params.append(filter_value)
                
            elif filter_type == 'y':  # Year
                try:
                    if '-' in filter_value:
                        start_year, end_year = filter_value.split('-', 1)
                        start_year = int(start_year.strip())
                        end_year = int(end_year.strip())
                        conditions.append("c.year BETWEEN ? AND ?")
                        params.extend([start_year, end_year])
                    else:
                        conditions.append("c.year = ?")
                        params.append(int(filter_value))
                except ValueError:
                    continue                
            elif filter_type == 'ya':  # Year Actual - exact series run
                try:
                    if '-' in filter_value:
                        start_year, end_year = filter_value.split('-', 1)
                        start_year = int(start_year.strip())
                        end_year = int(end_year.strip())
                        # Match series where start year AND end year match exactly
                        conditions.append("c.year = ? AND c.end_year = ?")
                        params.extend([start_year, end_year])
                    else:
                        # Single year - match content where year equals this (and no end_year or end_year same)
                        year_val = int(filter_value)
                        conditions.append("c.year = ? AND (c.end_year IS NULL OR c.end_year = ?)")
                        params.extend([year_val, year_val])
                except ValueError:
                    continue
                
            elif filter_type == 'r':  # Rating
                try:
                    conditions.append("c.rating >= ?")
                    params.append(float(filter_value))
                except ValueError:
                    continue
                
            elif filter_type == 'v':  # Votes
                try:
                    conditions.append("c.votes >= ?")
                    params.append(int(filter_value))
                except ValueError:
                    continue
                
            elif filter_type == 'type':  # Content type
                if filter_value in ['movie', 'series', 'miniseries', 'tv_movie', 'special', 'short_series', 'short_film']:
                    conditions.append("c.type = ?")
                    params.append(filter_value)
                
            elif filter_type == 'a':  # Actor (FTS5)
                if "JOIN content_actors" not in ' '.join(joins):
                    joins.append("JOIN content_actors ca ON c.content_id = ca.content_id")
                conditions.append("ca.actor_id IN (SELECT actor_id FROM actors_fts WHERE name MATCH ?)")
                params.append(filter_value)
                
            elif filter_type == 'd':  # Director (FTS5)
                if "JOIN content_directors" not in ' '.join(joins):
                    joins.append("JOIN content_directors cd ON c.content_id = cd.content_id")
                conditions.append("cd.director_id IN (SELECT director_id FROM directors_fts WHERE name MATCH ?)")
                params.append(filter_value)
                
            elif filter_type == 'g':  # Genre
                if "JOIN content_genres" not in ' '.join(joins):
                    joins.extend([
                        "JOIN content_genres cg ON c.content_id = cg.content_id",
                        "JOIN genres g ON cg.genre_id = g.genre_id"
                    ])
                conditions.append("LOWER(g.name) LIKE ?")
                params.append(f"%{filter_value.lower()}%")
                
            elif filter_type == 's':  # Synopsis (FTS5)
                conditions.append("c.content_id IN (SELECT content_id FROM content_fts WHERE synopsis MATCH ?)")
                params.append(filter_value)
        
        # Combine query parts
        if joins:
            query += " " + " ".join(joins)
        
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        
        query += " ORDER BY c.year DESC, c.rating DESC, c.votes DESC LIMIT 500"
        
        # Send query execution progress
        self.progress_queue.put(("progress", "Executing search query..."))
        
        cursor.execute(query, params)
        results = cursor.fetchall()
        
        return results
    
    def _get_movie_genres(self, content_id: str) -> List[str]:
        """Get genres for a specific movie/series."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT g.name
                FROM genres g
                JOIN content_genres cg ON g.genre_id = cg.genre_id
                WHERE cg.content_id = ?
                ORDER BY g.name
            ''', (content_id,))
            
            return [row[0] for row in cursor.fetchall()]
        except Exception:
            return []
    
    def _get_wishlist_info(self, content_id: str) -> Optional[Dict[str, Any]]:
        """Get wishlist information for content."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT priority, wishlist_notes, date_added
                FROM user_wishlist
                WHERE content_id = ?
            ''', (content_id,))
            
            result = cursor.fetchone()
            if result:
                return {
                    'priority': result[0],
                    'notes': result[1],
                    'date_added': result[2]
                }
            return None
        except Exception as e:
            logging.error(f"Error getting wishlist info for {content_id}: {e}")
            return None
    
    def _get_watched_movie_info(self, content_id: str) -> bool:
        """Check if movie has been watched."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT COUNT(*) FROM user_watched_movies
                WHERE content_id = ?
            ''', (content_id,))
            
            count = cursor.fetchone()[0]
            return count > 0
        except Exception as e:
            logging.error(f"Error getting watched movie info for {content_id}: {e}")
            return False
    
    def _get_watched_series_info(self, content_id: str) -> Optional[str]:
        """Get watched series seasons aggregated from per-season records."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT season_number FROM user_watched_series
                WHERE content_id = ?
                ORDER BY season_number
            ''', (content_id,))
            
            seasons = [row[0] for row in cursor.fetchall()]
            
            if not seasons:
                return None
            
            # Convert list of seasons to range string like "1-3,5"
            return self._seasons_list_to_range(seasons)
            
        except Exception as e:
            logging.error(f"Error getting watched series info for {content_id}: {e}")
            return None
    
    def _get_watched_series_info_with_date(self, content_id: str) -> Optional[Dict[str, Any]]:
        """Get watched series seasons and latest watch date."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT season_number, date_completed FROM user_watched_series
                WHERE content_id = ?
                ORDER BY season_number
            ''', (content_id,))
            
            rows = cursor.fetchall()
            if not rows:
                return None
            
            seasons = [row[0] for row in rows]
            dates = [row[1] for row in rows if row[1]]
            
            return {
                'seasons': self._seasons_list_to_range(seasons),
                'date': max(dates) if dates else None
            }
            
        except Exception as e:
            logging.error(f"Error getting watched series info with date for {content_id}: {e}")
            return None
    
    def _get_dislike_info(self, content_id: str) -> bool:
        """Check if content is marked as disliked."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT COUNT(*) FROM user_dislikes
                WHERE content_id = ?
            ''', (content_id,))
            count = cursor.fetchone()[0]
            return count > 0
        except Exception as e:
            logging.error(f"Error checking dislike: {e}")
            return False
    
    def _get_plex_info(self, content_id: str) -> bool:
        """Check if content is available on Plex."""
        try:
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT COUNT(*) FROM user_plex
                WHERE content_id = ?
            """, (content_id,))
            count = cursor.fetchone()[0]
            return count > 0
        except Exception as e:
            logging.error(f"Error checking plex status: {e}")
            return False
    
    def _get_investigate_info(self, content_id: str) -> bool:
        """Check if content is marked for investigation."""
        try:
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT COUNT(*) FROM user_investigate
                WHERE content_id = ?
            """, (content_id,))
            count = cursor.fetchone()[0]
            return count > 0
        except Exception as e:
            logging.error(f"Error checking investigate status: {e}")
            return False
    
    def _get_watched_movie_date(self, content_id: str) -> Optional[str]:
        """Get latest watch date for movie."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT date_watched FROM user_watched_movies
                WHERE content_id = ?
                ORDER BY date_watched DESC
                LIMIT 1
            ''', (content_id,))
            
            result = cursor.fetchone()
            return result[0] if result else None
            
        except Exception as e:
            logging.error(f"Error getting watched movie date for {content_id}: {e}")
            return None
    
    def _seasons_list_to_range(self, seasons: List[int]) -> str:
        """Convert list of season numbers to range string like '1-3,5,7-9'."""
        if not seasons:
            return ""
        
        seasons = sorted(set(seasons))  # Remove duplicates and sort
        ranges = []
        start = seasons[0]
        end = seasons[0]
        
        for i in range(1, len(seasons)):
            if seasons[i] == end + 1:
                end = seasons[i]
            else:
                # Gap found, save current range
                if start == end:
                    ranges.append(str(start))
                else:
                    ranges.append(f"{start}-{end}")
                start = seasons[i]
                end = seasons[i]
        
        # Add final range
        if start == end:
            ranges.append(str(start))
        else:
            ranges.append(f"{start}-{end}")
        
        return ','.join(ranges)
    
    def _get_person_biography(self, person_id: str, person_type: str) -> Dict[str, Any]:
        """Get biography information for an actor or director."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT birth_date, birth_place, death_date, death_place, nationality, 
                       education, biography_text, height, spouse, children, 
                       official_website, social_media_links
                FROM people_biography 
                WHERE person_id = ? AND person_type = ?
            ''', (person_id, person_type))
            
            result = cursor.fetchone()
            if result:
                return {
                    'birth_date': result[0],
                    'birth_place': result[1], 
                    'death_date': result[2],
                    'death_place': result[3],
                    'nationality': result[4],
                    'education': result[5],
                    'biography_text': result[6],
                    'height': result[7],
                    'spouse': result[8],
                    'children': result[9],
                    'official_website': result[10],
                    'social_media_links': result[11]
                }
            return {}
        except Exception as e:
            logging.error(f"Error getting biography for {person_id}: {e}")
            return {}
    
    def _get_content_awards(self, content_id: str) -> List[Dict[str, Any]]:
        """Get awards and nominations for specific content."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT award_name, award_ceremony, category, award_date, award_year, 
                       won, person_id, person_type, notes
                FROM awards 
                WHERE content_id = ? 
                ORDER BY award_year DESC, won DESC, award_name
            ''', (content_id,))
            
            results = cursor.fetchall()
            awards = []
            for row in results:
                awards.append({
                    'award_name': row[0],
                    'award_ceremony': row[1], 
                    'category': row[2],
                    'award_date': row[3],
                    'award_year': row[4],
                    'won': row[5],
                    'person_id': row[6],
                    'person_type': row[7],
                    'notes': row[8]
                })
            return awards
        except Exception as e:
            logging.error(f"Error getting awards for {content_id}: {e}")
            return []
    
    def _get_filming_locations(self, content_id: str) -> List[Dict[str, Any]]:
        """Get filming locations for specific content."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT location_name, location_type, address, city, region_state, 
                       country, coordinates, scenes_description, is_primary_location,
                       filming_start_date, filming_end_date
                FROM filming_locations 
                WHERE content_id = ? 
                ORDER BY is_primary_location DESC, location_name
            ''', (content_id,))
            
            results = cursor.fetchall()
            locations = []
            for row in results:
                locations.append({
                    'location_name': row[0],
                    'location_type': row[1],
                    'address': row[2], 
                    'city': row[3],
                    'region_state': row[4],
                    'country': row[5],
                    'coordinates': row[6],
                    'scenes_description': row[7],
                    'is_primary_location': row[8],
                    'filming_start_date': row[9],
                    'filming_end_date': row[10]
                })
            return locations
        except Exception as e:
            logging.error(f"Error getting filming locations for {content_id}: {e}")
            return []
    
    def _format_movie_result(self, movie: sqlite3.Row, searched_actor: str = None, show_synopsis: bool = False, 
                           show_complete_cast: bool = False, show_notes: bool = False, show_bio: bool = False,
                           show_awards: bool = False, show_locations: bool = False, wishlist_mode: bool = False, 
                           watched_list_mode: bool = False) -> List[str]:
        """Format movie result for display with ASCII symbols, genres, and wishlist/watchlist indicators."""
        result = []
        
        # Generate rating stars
        rating_stars = self._get_rating_stars(movie['rating'])
        
        # Generate type indicator
        # Wishlist mode: clean display (no type, stars, or genres)
        if wishlist_mode:
            type_indicator = ""
            rating_stars = ""
            genre_str = ""
        else:
            # Wishlist mode: clean display (no type, stars, or genres)
            if wishlist_mode:
                type_indicator = ""
                rating_stars = ""
                genre_str = ""
            else:
                type_indicator = "[M]" if movie['type'] in ['movie', 'tv_movie', 'special', 'short_film'] else "[S]"
        
                # Get genres for this content
        genres = self._get_movie_genres(movie['content_id'])
        genre_str = ", ".join(genres) if genres else "Unknown"
        
        # Check if synopsis exists and is meaningful
        has_synopsis = (movie['synopsis'] and 
                       movie['synopsis'] not in ['No synopsis available', 'Awaiting enrichment'] and 
                       len(movie['synopsis']) > 20)
        
        # Check if notes exist for this content
        notes_count = self._get_content_notes_count(movie['content_id'])
        has_notes = notes_count > 0
        
        # Check for awards/locations data availability (bio now shown per actor)
        has_awards = self._has_awards_data(movie['content_id'])
        has_locations = self._has_locations_data(movie['content_id'])
        
        # Check dislike status
        is_disliked = self._get_dislike_info(movie['content_id'])
        
        # Check plex status
        is_on_plex = self._get_plex_info(movie['content_id'])
        
        # Check investigate status
        is_investigate = self._get_investigate_info(movie['content_id'])
        
        # Check wishlist and watchlist status
        wishlist_info = self._get_wishlist_info(movie['content_id'])
        is_watched = False
        watched_seasons = None
        watched_date = None
        is_series_complete = False
        
        if movie['type'] in ['movie', 'tv_movie', 'special', 'short_film']:
            is_watched = self._get_watched_movie_info(movie['content_id'])
            if is_watched:
                watched_date = self._get_watched_movie_date(movie['content_id'])
        else:  # series, miniseries, short_series
            watched_info = self._get_watched_series_info_with_date(movie['content_id'])
            if watched_info:
                watched_seasons = watched_info['seasons']
                watched_date = watched_info['date']
            # Check if series fully watched for strikethrough
            is_series_complete = self._check_series_fully_watched(
                movie['content_id'], 
                movie['num_seasons']
            )
        
        # Main info line with symbols
        runtime_str = f"{movie['runtime']}min" if movie['runtime'] else "N/A"
        rating_str = f"{movie['rating']}/10" if movie['rating'] else "N/A"
        votes_str = f"{movie['votes']:,}" if movie['votes'] else "0"
        
        # Add indicators for available additional data
        indicators = []
        if has_synopsis and not show_synopsis:
            indicators.append("s*")
        if has_notes and not show_notes:
            indicators.append(f"n*({notes_count})")
        # Bio now shown per actor name, not as end indicator
        if has_awards and not show_awards:
            indicators.append("aw*")
        if has_locations and not show_locations:
            indicators.append("loc*")
        
        # Dislike indicator will be shown in display formatter, not here
        
        # Add wishlist indicator
        if wishlist_info:
            if wishlist_info['priority'] != 5:
                indicators.append(f"w*({wishlist_info['priority']})")
            else:
                indicators.append("w*")
        
        # Add watched indicator
        if is_watched or watched_seasons:
            indicators.append("watched*")
        
        indicator_str = " :: " + " ".join(indicators) if indicators else ""
        
        # Add dislike marker for display formatting
        dislike_marker = "DISLIKE_MARKER:" if is_disliked else ""
        
        # Add plex marker for display formatting
        plex_marker = "PLEX_MARKER:" if is_on_plex else ""
        
        # Add investigate marker for display formatting
        investigate_marker = "INVESTIGATE_MARKER:" if is_investigate else ""
        
        # Handle series vs movie display
        if movie['type'] in ['series', 'miniseries', 'short_series']:
            # Series group (series, miniseries, short_series): show start-end year and seasons
            year_str = str(movie['year']) if movie['year'] else "Unknown"
            if movie['end_year'] and movie['end_year'] != movie['year']:
                year_str += f"-{movie['end_year']}"
            
            # Handle missing season data
            if movie['num_seasons'] and movie['num_seasons'] > 0:
                seasons_str = f"{movie['num_seasons']} seasons"
            else:
                seasons_str = "Seasons unknown"
            
            # Add prefix based on mode and completion status
            if watched_list_mode:
                # In watched list view, always show watched status
                if is_series_complete:
                    prefix = "SERIES_COMPLETE:"
                else:
                    prefix = "SERIES_WATCHING:"
            else:
                # In normal view, don't show watched prefixes
                prefix = ""
            if wishlist_mode:
                # Clean wishlist display
                title_line = f"WISHLIST_TITLE:{investigate_marker}{dislike_marker}{prefix}{plex_marker}ID: {movie['content_id']} {movie['title']} | ({year_str}) | {seasons_str} | {rating_str} | {votes_str} votes{indicator_str}"
            else:
                # Full display with type indicator and ID
                title_line = f"{investigate_marker}{dislike_marker}{prefix}{type_indicator} {plex_marker}ID: {movie['content_id']} {movie['title']} | ({year_str}) | {seasons_str} | {rating_str} | {votes_str} votes{indicator_str}"
        else:
            # Movie group (movie, tv_movie, special, short_film): add prefix only in watched list mode
            if watched_list_mode:
                # In watched list view, always show watched prefix
                prefix = "MOVIE_WATCHED:"
            else:
                prefix = ""
            if wishlist_mode:
                # Clean wishlist display
                title_line = f"WISHLIST_TITLE:{investigate_marker}{dislike_marker}{prefix}{plex_marker}ID: {movie['content_id']} {movie['title']} | ({movie['year']}) | {runtime_str} | {rating_str} | {votes_str} votes{indicator_str}"
            else:
                # Full display with type indicator and ID
                title_line = f"{investigate_marker}{dislike_marker}{prefix}{type_indicator} {plex_marker}ID: {movie['content_id']} {movie['title']} | ({movie['year']}) | {runtime_str} | {rating_str} | {votes_str} votes{indicator_str}"
        
        result.append(title_line)
        
        # Get and display actors - 2 main actors by default, complete cast with /c
        actors = self._get_movie_actors(movie['content_id'], searched_actor)
        if actors:
            # Debug logging to track cast display
            logging.debug(f"Movie: {movie['title']}, Total actors: {len(actors)}, Show complete cast: {show_complete_cast}")
            
            # Default: show 2 main actors (first 2 in IMDB billing order)
            # With /c flag: show complete cast
            if show_complete_cast:
                display_actors = actors  # Show all actors when /c flag used
                logging.debug(f"Showing complete cast: {len(display_actors)} actors")
            else:
                # Default behavior: show 2 main actors (first 2 in billing order)
                display_actors = actors[:2]
                logging.debug(f"Showing main cast: {len(display_actors)} actors")
            
            # Format actor names with bio indicators
            formatted_actors = []
            for actor_name, has_bio in display_actors:
                if has_bio:
                    formatted_name = f"{actor_name} *Bio"
                else:
                    formatted_name = actor_name
                
                # Highlight searched actor if applicable
                if searched_actor and searched_actor.lower() in actor_name.lower():
                    formatted_actors.append(f"* {formatted_name}")
                else:
                    formatted_actors.append(formatted_name)
            
            # Show actors with feedback for incomplete/empty cast
            if len(display_actors) == 0:
                result.append("    -> Cast: No cast in database")
            else:
                actors_line = f"    -> Cast: {', '.join(formatted_actors)}"
                # Add [end] marker if showing all available actors with /c or if less than 2
                if show_complete_cast or len(display_actors) < 2:
                    actors_line += " [end]"
                result.append(actors_line)
        
        # Show watched info with date
        if watched_seasons:
            date_str = f" on {self._format_display_date(watched_date)}" if watched_date else ""
            result.append(f"    -> Watched: Seasons {watched_seasons}{date_str}")
        elif is_watched and watched_date:
            result.append(f"    -> Watched: {self._format_display_date(watched_date)}")
        
        # Synopsis as full paragraph when requested
        if show_synopsis:
            if has_synopsis:
                # Show full synopsis (no truncation)
                result.append(f"    Synopsis: {movie['synopsis']}")
                # Only add space after substantial synopsis content
                if len(movie['synopsis']) > 100:
                    result.append("")
            else:
                result.append("    Synopsis: Not available")
        
        # Biography display when requested
        if show_bio:
            bio_data = self._format_biography_display(movie['content_id'], searched_actor)
            if bio_data:
                result.extend(bio_data)
                # Only add space after substantial bio content (more than just "No data available")
                if len(bio_data) > 2 and not any("No biography data available" in line for line in bio_data):
                    result.append("")
        
        # Awards display when requested
        if show_awards:
            awards_data = self._format_awards_display(movie['content_id'])
            if awards_data:
                result.extend(awards_data)
                # Only add space after substantial awards content
                if len(awards_data) > 2 and not any("No awards data available" in line for line in awards_data):
                    result.append("")
        
        # Locations display when requested
        if show_locations:
            locations_data = self._format_locations_display(movie['content_id'])
            if locations_data:
                result.extend(locations_data)
                # Only add space after substantial locations content
                if len(locations_data) > 2 and not any("No location data available" in line for line in locations_data):
                    result.append("")
        
        # Notes display when requested (keep at end)
        if show_notes:
            notes = self._get_content_notes(movie['content_id'])
            if notes:
                result.append(f"    Notes ({len(notes)}):")
                for i, note in enumerate(notes, 1):
                    date_part = note[2][:10] if note[2] else "Unknown date"
                    result.append(f"      {i}. [{date_part}] {note[1]}")
                # Only add space after multiple notes
                if len(notes) > 1:
                    result.append("")
            else:
                result.append("    Notes: No notes available")
        
        return result
    
    def _has_bio_data(self, content_id: str) -> bool:
        """Check if biography data exists for actors/directors in this content."""
        try:
            cursor = self.connection.cursor()
            # Check if any actors or directors for this content have biography data
            cursor.execute('''
                SELECT 1 FROM people_biography pb
                WHERE (pb.person_id IN (
                    SELECT ca.actor_id FROM content_actors ca WHERE ca.content_id = ?
                ) AND pb.person_type = 'actor')
                OR (pb.person_id IN (
                    SELECT cd.director_id FROM content_directors cd WHERE cd.content_id = ?
                ) AND pb.person_type = 'director')
                LIMIT 1
            ''', (content_id, content_id))
            return cursor.fetchone() is not None
        except Exception:
            return False
    
    def _has_awards_data(self, content_id: str) -> bool:
        """Check if awards data exists for this content."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('SELECT 1 FROM awards WHERE content_id = ? LIMIT 1', (content_id,))
            return cursor.fetchone() is not None
        except Exception:
            return False
    
    def _has_locations_data(self, content_id: str) -> bool:
        """Check if filming locations data exists for this content."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('SELECT 1 FROM filming_locations WHERE content_id = ? LIMIT 1', (content_id,))
            return cursor.fetchone() is not None
        except Exception:
            return False
    
    def _format_biography_display(self, content_id: str, searched_actor: str = None) -> List[str]:
        """Format biography information for display."""
        result = []
        
        try:
            cursor = self.connection.cursor()
            
            # Get actors with biography data
            cursor.execute('''
                SELECT a.actor_id, a.name, pb.birth_date, pb.birth_place, pb.nationality,
                       pb.biography_text, pb.height, pb.spouse, pb.children
                FROM actors a
                JOIN content_actors ca ON a.actor_id = ca.actor_id
                JOIN people_biography pb ON a.actor_id = pb.person_id 
                WHERE ca.content_id = ? AND pb.person_type = 'actor'
                ORDER BY ca.billing_order
            ''', (content_id,))
            
            actor_bios = cursor.fetchall()
            
            # Get directors with biography data
            cursor.execute('''
                SELECT d.director_id, d.name, pb.birth_date, pb.birth_place, pb.nationality,
                       pb.biography_text, pb.height, pb.spouse, pb.children
                FROM directors d
                JOIN content_directors cd ON d.director_id = cd.director_id
                JOIN people_biography pb ON d.director_id = pb.person_id
                WHERE cd.content_id = ? AND pb.person_type = 'director'
            ''', (content_id,))
            
            director_bios = cursor.fetchall()
            
            if not actor_bios and not director_bios:
                return ["    Biography: No biography data available"]
            
            result.append("    Biography:")
            
            # Display actor biographies (prioritize searched actor)
            if actor_bios:
                displayed_actors = []
                
                # If we have a searched actor, show them first
                if searched_actor:
                    for bio in actor_bios:
                        if searched_actor.lower() in bio[1].lower():
                            displayed_actors.append(bio)
                            break
                    
                    # Add remaining actors
                    for bio in actor_bios:
                        if bio not in displayed_actors:
                            displayed_actors.append(bio)
                else:
                    displayed_actors = actor_bios
                
                for bio in displayed_actors[:2]:  # Show max 2 actor bios
                    bio_lines = self._format_person_bio(bio[1], bio[2], bio[3], bio[4], bio[5], bio[6], bio[7], bio[8], "Actor")
                    result.extend(bio_lines)
            
            # Display director biographies
            if director_bios:
                for bio in director_bios[:1]:  # Show max 1 director bio
                    bio_lines = self._format_person_bio(bio[1], bio[2], bio[3], bio[4], bio[5], bio[6], bio[7], bio[8], "Director")
                    result.extend(bio_lines)
            
            return result
            
        except Exception as e:
            logging.error(f"Error formatting biography display: {e}")
            return ["    Biography: Error retrieving biography data"]
    
    def _format_person_bio(self, name: str, birth_date: str, birth_place: str, nationality: str, 
                          biography_text: str, height: int, spouse: str, children: int, role: str) -> List[str]:
        """Format individual person biography."""
        result = []
        
        # Name and role header
        result.append(f"      * {name} ({role})")
        
        # Birth info
        birth_info = []
        if birth_date:
            birth_info.append(f"Born: {birth_date}")
        if birth_place:
            birth_info.append(f"in {birth_place}")
        if birth_info:
            result.append(f"        {' '.join(birth_info)}")
        
        # Nationality and physical info
        personal_info = []
        if nationality:
            personal_info.append(f"Nationality: {nationality}")
        if height:
            personal_info.append(f"Height: {height}cm")
        if personal_info:
            result.append(f"        {' | '.join(personal_info)}")
        
        # Family info
        family_info = []
        if spouse:
            family_info.append(f"Spouse: {spouse}")
        if children:
            family_info.append(f"Children: {children}")
        if family_info:
            result.append(f"        {' | '.join(family_info)}")
        
        # Biography text (full text)
        if biography_text:
            result.append(f"        Bio: {biography_text}")
        
        return result
    
    def _format_awards_display(self, content_id: str) -> List[str]:
        """Format awards information for display."""
        result = []
        
        try:
            awards = self._get_content_awards(content_id)
            
            if not awards:
                return ["    Awards: No awards data available"]
            
            result.append("    Awards & Nominations:")
            
            # Group awards by type (wins vs nominations)
            wins = [a for a in awards if a['won']]
            nominations = [a for a in awards if not a['won']]
            
            # Display wins first
            if wins:
                result.append("      Wins:")
                for award in wins[:5]:  # Show max 5 wins
                    year_str = f" ({award['award_year']})" if award['award_year'] else ""
                    result.append(f"        * {award['award_name']} - {award['category']}{year_str}")
            
            # Display nominations
            if nominations:
                result.append("      Nominations:")
                for award in nominations[:5]:  # Show max 5 nominations
                    year_str = f" ({award['award_year']})" if award['award_year'] else ""
                    result.append(f"        * {award['award_name']} - {award['category']}{year_str}")
            
            # Summary line if there are more awards
            total_awards = len(awards)
            if total_awards > 10:
                result.append(f"      ... and {total_awards - 10} more awards/nominations")
            
            return result
            
        except Exception as e:
            logging.error(f"Error formatting awards display: {e}")
            return ["    Awards: Error retrieving awards data"]
    
    def _format_locations_display(self, content_id: str) -> List[str]:
        """Format filming locations information for display."""
        result = []
        
        try:
            locations = self._get_filming_locations(content_id)
            
            if not locations:
                return ["    Filming Locations: No location data available"]
            
            result.append("    Filming Locations:")
            
            # Show primary locations first
            primary_locations = [loc for loc in locations if loc['is_primary_location']]
            other_locations = [loc for loc in locations if not loc['is_primary_location']]
            
            # Display primary locations
            if primary_locations:
                result.append("      Primary Locations:")
                for loc in primary_locations[:3]:  # Show max 3 primary locations
                    location_str = self._format_single_location(loc)
                    result.append(f"        * {location_str}")
            
            # Display other significant locations
            if other_locations:
                result.append("      Other Locations:")
                for loc in other_locations[:4]:  # Show max 4 other locations
                    location_str = self._format_single_location(loc)
                    result.append(f"        * {location_str}")
            
            # Summary line if there are more locations
            total_locations = len(locations)
            if total_locations > 7:
                result.append(f"      ... and {total_locations - 7} more filming locations")
            
            return result
            
        except Exception as e:
            logging.error(f"Error formatting locations display: {e}")
            return ["    Filming Locations: Error retrieving location data"]
    
    def _format_single_location(self, location: Dict[str, Any]) -> str:
        """Format a single filming location for display."""
        location_parts = []
        
        # Location name
        if location['location_name']:
            location_parts.append(location['location_name'])
        
        # City, region, country
        place_parts = []
        if location['city']:
            place_parts.append(location['city'])
        if location['region_state']:
            place_parts.append(location['region_state'])
        if location['country']:
            place_parts.append(location['country'])
        
        if place_parts:
            location_parts.append(f"({', '.join(place_parts)})")
        
        # Location type
        if location['location_type']:
            location_parts.append(f"[{location['location_type']}]")
        
        # Scene description (truncated)
        if location['scenes_description']:
            desc = location['scenes_description'][:50] + "..." if len(location['scenes_description']) > 50 else location['scenes_description']
            location_parts.append(f"- {desc}")
        
        return " ".join(location_parts)
    
    def _get_rating_stars(self, rating):
        """Generate star rating symbols based on numeric rating."""
        if not rating:
            return "***"
        
        if rating >= 9.0:
            return "***"
        elif rating >= 7.0:
            return "**-"
        else:
            return "*--"
    
    def _get_movie_actors(self, content_id: str, searched_actor: str = None) -> List[Tuple[str, bool]]:
        """Get list of actors for a specific movie in IMDB billing order with bio availability.
        
        Returns:
            List of tuples (actor_name, has_bio)
        """
        try:
            cursor = self.connection.cursor()
            
            if searched_actor:
                # When searching by actor, put the searched actor first, then preserve billing order
                cursor.execute('''
                    SELECT a.name, a.actor_id
                    FROM actors a
                    JOIN content_actors ca ON a.actor_id = ca.actor_id
                    WHERE ca.content_id = ?
                    ORDER BY 
                        CASE WHEN LOWER(a.name) LIKE ? THEN 0 ELSE 1 END,
                        ca.billing_order
                ''', (content_id, f"%{searched_actor.lower()}%"))
            else:
                # Default: preserve IMDB billing order (most important actors first)
                cursor.execute('''
                    SELECT a.name, a.actor_id
                    FROM actors a
                    JOIN content_actors ca ON a.actor_id = ca.actor_id
                    WHERE ca.content_id = ?
                    ORDER BY ca.billing_order
                ''', (content_id,))
            
            actors_data = cursor.fetchall()
            
            # Check bio availability for each actor
            result = []
            for actor_name, actor_id in actors_data:
                # Check if bio exists for this actor
                cursor.execute('''
                    SELECT 1 FROM people_biography 
                    WHERE person_id = ? AND person_type = 'actor' 
                    LIMIT 1
                ''', (actor_id,))
                has_bio = cursor.fetchone() is not None
                result.append((actor_name, has_bio))
            
            return result
        except Exception as e:
            logging.error(f"Error getting actors with bio info: {e}")
            return []

    def _refresh_content_display(self, content: sqlite3.Row, original_filters: List[Dict[str, str]]) -> List[str]:
        """
        Refresh content display after note/wishlist/watchlist operations for dynamic updates.
        
        This method reconstructs the content display with current data,
        ensuring visual confirmation of changes without confirmation messages.
        """
        try:
            # Check what display flags were used in the original search
            show_synopsis, show_complete_cast, show_notes, show_bio, show_awards, show_locations = self._check_display_flags(original_filters)
            
            # For note operations, always show notes to provide visual confirmation
            if any(f['type'] == 'n' and f['value'] == 'show_notes' for f in original_filters):
                show_notes = True
            
            # Format the updated content with current data
            result = self._format_movie_result(
                content, 
                None,  # No searched actor highlighting needed
                show_synopsis, 
                show_complete_cast, 
                show_notes,
                show_bio, 
                show_awards, 
                show_locations
            )
            
            return result
            
        except Exception as e:
            logging.error(f"Error refreshing content display: {e}")
            return [f"Error refreshing display: {str(e)}"]

    # WISHLIST AND WATCHLIST HANDLERS
    
    def _handle_add_wishlist(self, command: str) -> List[str]:
        """Handle add to wishlist command with smart display logic."""
        try:
            logging.info(f"Processing add wishlist command: {command}")
            
            # Parse command: add/wishlist/filters[/priority*N][/* notes]
            parts = command.split('/', 2)[2]  # Skip 'add/wishlist/'
            
            # Extract priority and notes if present
            priority = 5  # Default priority
            notes = None
            filters_str = parts
            
            # Check for notes (last part starts with *)
            if '/*' in parts:
                filters_str, notes = parts.rsplit('/*', 1)
                notes = notes.strip()
            
            # Check for priority in remaining filters
            filter_parts = filters_str.split('/')
            clean_filters = []
            
            for part in filter_parts:
                if part.startswith('priority*'):
                    try:
                        priority = int(part.split('*')[1])
                        if priority == 0:
                            priority = None
                        elif not (1 <= priority <= 10):
                            return ["Priority must be 1-10, or 0 to remove"]
                    except ValueError:
                        return ["Invalid priority format. Use: priority*N where N is 1-10"]
                else:
                    clean_filters.append(part)
            
            # Rebuild filter string without priority
            filters_str = '/'.join(clean_filters)
            
            # Parse filters
            filters = self._parse_filters(filters_str)
            
            # Check if using ID filter (direct access) - do this FIRST
            has_id = any(f['type'] == 'id' for f in filters)
            
            # Validate required filters ONLY if not using ID
            if not has_id:
                has_title = any(f['type'] == 't' for f in filters)
                has_year = any(f['type'] in ['y', 'ya'] for f in filters)
                has_type = any(f['type'] == 'type' for f in filters)
                
                if not (has_title and has_year and has_type):
                    return ["Add to wishlist requires title (t*), year (y* or ya*), and type (movies/series), OR use id*"]
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                if has_id:
                    return ["No content found with that ID"]
                return ["No content found matching your criteria"]
            elif len(matching_content) > 1 and not has_id:
                # Multiple matches - show options
                output = [
                    f"Multiple matches found ({len(matching_content)} items):",
                    "",
                    "Please be more specific. Content options:"
                ]
                for i, content in enumerate(matching_content[:10], 1):
                    title_info = self._format_content_summary(content)
                    output.append(f"{i:2}. {title_info}")
                
                if len(matching_content) > 10:
                    output.append(f"    ... and {len(matching_content) - 10} more")
                
                output.append("")
                output.append("Use more specific filters to narrow down to one item")
                return output
            
            # Single match - add to wishlist
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            # SMART DISPLAY: Detect content type for appropriate wishlist view
            content_type = content['type']  # 'movie' or 'series'
            
            # Check if item already exists
            cursor.execute('SELECT priority, wishlist_notes FROM user_wishlist WHERE content_id = ?', (content['content_id'],))
            existing = cursor.fetchone()
            
            if existing:
                # Update existing item
                cursor.execute("""
                    UPDATE user_wishlist 
                    SET priority = ?, wishlist_notes = ?
                    WHERE content_id = ?
                """, (priority, notes, content['content_id']))
                
                self.connection.commit()
                old_priority = existing[0]
                
                if old_priority == priority:
                    logging.info(f"Updated notes for {content['title']} (priority unchanged: {priority})")
                else:
                    logging.info(f"Updated {content['title']} priority: {old_priority} → {priority}")
            else:
                # Insert new item
                cursor.execute("""
                    INSERT INTO user_wishlist (content_id, priority, wishlist_notes)
                    VALUES (?, ?, ?)
                """, (content['content_id'], priority, notes))
                
                self.connection.commit()
                logging.info(f"Added {content['title']} to wishlist with priority {priority}")
            
            # SMART DISPLAY: Show full wishlist with appropriate section first
            # Movie group: movie, tv_movie, special, short_film → show movies first
            # Series group: series, miniseries, short_series → show series first
            if content_type in ['movie', 'tv_movie', 'special', 'short_film']:
                logging.info(f"Smart display: Showing full wishlist with movies first after adding {content_type}")
                return self._handle_view_wishlist(None, None, display_order='movies_first')
            else:  # series, miniseries, short_series
                logging.info(f"Smart display: Showing full wishlist with series first after adding {content_type}")
                return self._handle_view_wishlist(None, None, display_order='series_first')
            
        except Exception as e:
            logging.error(f"Error adding to wishlist: {e}")
            if VERBOSE_DEBUG:
                return [f"Failed to add to wishlist: {str(e)}", "Check log for details"]
            return [f"Error adding to wishlist: {str(e)}"]
    
    def _handle_remove_wishlist(self, command: str) -> List[str]:
        """Handle remove from wishlist command."""
        try:
            logging.info(f"Processing remove wishlist command: {command}")
            
            # Parse: del/wishlist/filters
            filter_part = command.split('/', 2)[2]  # Skip 'del/wishlist/'
            filters = self._parse_filters(filter_part)
            
            # Check if using ID filter (direct access)
            has_id = any(f['type'] == 'id' for f in filters)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                if has_id:
                    return ["No content found with that ID"]
                return ["No content found matching your criteria"]
            elif len(matching_content) > 1 and not has_id:
                return ["Multiple matches found. Please be more specific"]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            # Check if item is in wishlist
            cursor.execute('SELECT wishlist_id FROM user_wishlist WHERE content_id = ?', (content['content_id'],))
            if not cursor.fetchone():
                return [f"{content['title']} ({content['year']}) is not in your wishlist"]
            
            # Remove from wishlist
            cursor.execute('DELETE FROM user_wishlist WHERE content_id = ?', (content['content_id'],))
            self.connection.commit()
            
            logging.info(f"Removed {content['title']} from wishlist")
            
            # Return updated content display
            # Show full wishlist after update for context
            return self._handle_view_wishlist(None)
            
        except Exception as e:
            logging.error(f"Error removing from wishlist: {e}")
            return [f"Error removing from wishlist: {str(e)}"]
    

    def _check_series_fully_watched(self, content_id: str, num_seasons: int) -> bool:
        """
        Check if all available seasons of a series have been watched.
        
        Args:
            content_id: The series ID
            num_seasons: Total seasons available in database
            
        Returns:
            True if all seasons watched, False otherwise
        """
        try:
            if not num_seasons or num_seasons == 0:
                return False
            
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT MAX(season_number) as max_watched
                FROM user_watched_series
                WHERE content_id = ?
            """, (content_id,))
            
            result = cursor.fetchone()
            if not result or not result[0]:
                return False
            
            max_watched = result[0]
            return max_watched >= num_seasons
            
        except Exception as e:
            logging.error(f"Error checking if series fully watched: {e}")
            return False
    
    def _scan_for_new_seasons(self) -> List[Dict[str, Any]]:
        """
        Scan watched series for new seasons available in database.
        
        Returns:
            List of dicts with series info that have new seasons
        """
        try:
            cursor = self.connection.cursor()
            
            # Find watched series NOT currently on wishlist
            cursor.execute("""
                SELECT DISTINCT
                    ws.content_id,
                    c.title,
                    c.year,
                    c.end_year,
                    c.num_seasons,
                    MAX(ws.season_number) as last_watched_season,
                    MAX(ws.date_completed) as last_watch_date
                FROM user_watched_series ws
                JOIN content c ON ws.content_id = c.content_id
                WHERE ws.content_id NOT IN (
                    SELECT content_id FROM user_wishlist
                )
                GROUP BY ws.content_id
                HAVING c.num_seasons > MAX(ws.season_number)
            """)
            
            new_seasons = []
            for row in cursor.fetchall():
                new_seasons.append({
                    'content_id': row[0],
                    'title': row[1],
                    'year': row[2],
                    'end_year': row[3],
                    'total_seasons': row[4],
                    'last_watched': row[5],
                    'last_date': row[6]
                })
            
            return new_seasons
            
        except Exception as e:
            logging.error(f"Error scanning for new seasons: {e}")
            return []
    
    def _auto_add_to_wishlist(self, content_id: str, priority: int = 5) -> bool:
        """
        Auto-add series back to wishlist when new seasons detected.
        
        Args:
            content_id: Series ID to add
            priority: Priority level (default 5)
            
        Returns:
            True if added successfully
        """
        try:
            cursor = self.connection.cursor()
            
            # Check if already on wishlist
            cursor.execute("SELECT 1 FROM user_wishlist WHERE content_id = ?", (content_id,))
            if cursor.fetchone():
                return False
            
            # Add to wishlist
            cursor.execute("""
                INSERT INTO user_wishlist (content_id, priority, wishlist_notes, date_added)
                VALUES (?, ?, 'Auto-added: New season available', CURRENT_TIMESTAMP)
            """, (content_id, priority))
            
            self.connection.commit()
            return True
            
        except Exception as e:
            logging.error(f"Error auto-adding to wishlist: {e}")
            return False

    def _handle_view_wishlist(self, priority_filter: Optional[int], content_type_filter: Optional[str] = None, display_order: str = 'movies_first') -> List[str]:
        """
        Handle view wishlist with categories and new season detection.
        
        Args:
            priority_filter: Filter by minimum priority
            content_type_filter: Filter by content type ('movie' or 'series')
            display_order: 'movies_first' or 'series_first' - controls section order
        
        Displays:
        - Movies section (with priorities)
        - Series section (with priorities)
        - Not Yet Prioritized section
        - Auto-scans for series with new seasons and adds them back
        """
        try:
            cursor = self.connection.cursor()
            
            # SCAN FOR NEW SEASONS (background check)
            new_season_series = self._scan_for_new_seasons()
            added_count = 0
            
            for series in new_season_series:
                if self._auto_add_to_wishlist(series['content_id'], priority=5):
                    added_count += 1
                    logging.info(f"Auto-added {series['title']} to wishlist - new season available")
            
            # Build output
            output = ["WISHLIST", "=" * 80, ""]
            
            if added_count > 0:
                output.append(f"✓ Scanned watched series: {added_count} with new seasons added to wishlist")
                output.append("")
            
            # Build WHERE clause
            where_parts = []
            params = []
            if priority_filter is not None:
                where_parts.append('w.priority >= ?')
                params.append(priority_filter)
            if content_type_filter is not None:
                # Expand type filters to include related types
                if content_type_filter == 'series':
                    # Include all series-like types
                    where_parts.append('c.type IN (?, ?, ?)')
                    params.extend(['series', 'miniseries', 'short_series'])
                elif content_type_filter == 'movie':
                    # Include all movie-like types
                    where_parts.append('c.type IN (?, ?, ?, ?)')
                    params.extend(['movie', 'tv_movie', 'special', 'short_film'])
                else:
                    # Exact match for specific type filter
                    where_parts.append('c.type = ?')
                    params.append(content_type_filter)
            where_clause = 'WHERE ' + ' AND '.join(where_parts) if where_parts else ''
            
            cursor.execute(f"""
                SELECT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons,
                       c.runtime, c.rating, c.votes, c.synopsis, w.priority, w.wishlist_notes
                FROM user_wishlist w
                JOIN content c ON w.content_id = c.content_id
                {where_clause}
                ORDER BY 
                    CASE WHEN c.type = 'series' AND EXISTS (
                        SELECT 1 FROM user_watched_series ws WHERE ws.content_id = c.content_id
                    ) THEN 0 ELSE 1 END,
                    c.type, w.priority ASC, c.rating DESC
            """, tuple(params))
            
            all_items = cursor.fetchall()
            
            if not all_items:
                return ["Your wishlist is empty"]
            
            # Separate into categories
            # Movies category: movie, tv_movie, special, short_film
            # Series category: series, miniseries, short_series
            movies_custom = []
            movies_default = []
            series_custom = []
            series_default = []
            
            for row in all_items:
                content_dict = {
                    'content_id': row[0], 'title': row[1], 'type': row[2],
                    'year': row[3], 'end_year': row[4], 'num_seasons': row[5],
                    'runtime': row[6], 'rating': row[7], 'votes': row[8], 
                    'synopsis': row[9]
                }
                priority = row[10]
                notes = row[11]
                
                # Check if series is fully watched (for strikethrough)
                is_completed = False
                if content_dict['type'] in ['series', 'miniseries', 'short_series']:
                    is_completed = self._check_series_fully_watched(
                        content_dict['content_id'], 
                        content_dict['num_seasons']
                    )
                
                item_data = (content_dict, priority, notes, is_completed)
                
                # Group by content type category
                if content_dict['type'] in ['movie', 'tv_movie', 'special', 'short_film']:
                    if priority and priority != 5:
                        movies_custom.append(item_data)
                    else:
                        movies_default.append(item_data)
                else:  # series, miniseries, short_series
                    if priority and priority != 5:
                        series_custom.append(item_data)
                    else:
                        series_default.append(item_data)
            
            # Define helper function for displaying movies section
            def display_movies_section():
                if not (movies_custom or movies_default) or content_type_filter == 'series':
                    return
                    
                output.append("MOVIES")
                output.append("-" * 80)
                output.append("")
                
                # Helper to display grouped movies with sub-headers
                def display_movie_group(items, section_title=None):
                    if not items:
                        return
                    
                    if section_title:
                        output.append(section_title)
                        output.append("")
                    
                    # Group by content type
                    type_groups = {}
                    for item in items:
                        content_type = item[0]['type']
                        if content_type not in type_groups:
                            type_groups[content_type] = []
                        type_groups[content_type].append(item)
                    
                    # Display in order: movie, tv_movie, special, short_film
                    type_order = ['movie', 'tv_movie', 'special', 'short_film']
                    type_labels = {
                        'movie': 'Movies:',
                        'tv_movie': 'TV Movies:',
                        'special': 'Specials:',
                        'short_film': 'Short Films:'
                    }
                    
                    first_group = True
                    for content_type in type_order:
                        if content_type in type_groups:
                            if not first_group:
                                output.append("")
                            # Only show sub-header if there are multiple types in this section
                            if len(type_groups) > 1:
                                output.append(type_labels[content_type])
                                output.append("")
                            first_group = False
                            
                            for content_dict, priority, notes, is_completed in type_groups[content_type]:
                                formatted = self._format_movie_result(content_dict, wishlist_mode=True)
                                if notes and 'Auto-added: New season' not in notes:
                                    formatted.append(f"    Wishlist Note: {notes}")
                                output.extend(formatted)
                
                # Display prioritized movies
                display_movie_group(movies_custom)
                
                # Display default priority movies
                if movies_default:
                    if movies_custom:
                        output.append("")
                    display_movie_group(movies_default, "Not Yet Prioritized (Movies):")
            
            # Define helper function for displaying series section
            def display_series_section():
                if not (series_custom or series_default) or content_type_filter == 'movie':
                    return
                
                # Add separator if movies were displayed
                if (movies_custom or movies_default) and content_type_filter != 'series' and output[-1] != "":
                    output.append("")
                    output.append("=" * 80)
                
                output.append("SERIES")
                output.append("-" * 80)
                output.append("")
                
                # Helper to display grouped series with sub-headers
                def display_series_group(items, section_title=None):
                    if not items:
                        return
                    
                    if section_title:
                        output.append(section_title)
                        output.append("")
                    
                    # Group by content type
                    type_groups = {}
                    for item in items:
                        content_type = item[0]['type']
                        if content_type not in type_groups:
                            type_groups[content_type] = []
                        type_groups[content_type].append(item)
                    
                    # Display in order: series, miniseries, short_series
                    type_order = ['series', 'miniseries', 'short_series']
                    type_labels = {
                        'series': 'Series:',
                        'miniseries': 'Miniseries:',
                        'short_series': 'Short Series:'
                    }
                    
                    first_group = True
                    for content_type in type_order:
                        if content_type in type_groups:
                            if not first_group:
                                output.append("")
                            # Only show sub-header if there are multiple types in this section
                            if len(type_groups) > 1:
                                output.append(type_labels[content_type])
                                output.append("")
                            first_group = False
                            
                            for content_dict, priority, notes, is_completed in type_groups[content_type]:
                                formatted = self._format_movie_result(content_dict, wishlist_mode=True)
                                
                                # Show completion status or new season message
                                if is_completed:
                                    watched_info = self._get_watched_series_info_with_date(content_dict['content_id'])
                                    if watched_info and watched_info['date']:
                                        formatted.append(f"    ⚠ ALL SEASONS WATCHED ({self._format_display_date(watched_info['date'])})")
                                elif notes and 'Auto-added: New season' in notes:
                                    # Show previously watched info
                                    watched_info = self._get_watched_series_info_with_date(content_dict['content_id'])
                                    if watched_info:
                                        formatted.append(f"    Previously watched: Seasons {watched_info['seasons']} ({self._format_display_date(watched_info['date'])})")
                                        new_season = content_dict['num_seasons']
                                        formatted.append(f"    ✓ NEW: Season {new_season} now available")
                                elif notes and 'Auto-added' not in notes:
                                    formatted.append(f"    Wishlist Note: {notes}")
                                
                                output.extend(formatted)
                
                # Display prioritized series
                display_series_group(series_custom)
                
                # Display default priority series
                if series_default:
                    if series_custom:
                        output.append("")
                    display_series_group(series_default, "Not Yet Prioritized (Series):")
            
            # Display sections in order based on display_order parameter
            if display_order == 'series_first':
                display_series_section()
                if (series_custom or series_default) and (movies_custom or movies_default):
                    output.append("")
                    output.append("=" * 80)
                display_movies_section()
            else:  # Default: movies_first
                display_movies_section()
                display_series_section()
            
            # Filter out completed items for next view
            cursor.execute("""
                DELETE FROM user_wishlist
                WHERE content_id IN (
                    SELECT w.content_id
                    FROM user_wishlist w
                    JOIN content c ON w.content_id = c.content_id
                    JOIN user_watched_series ws ON c.content_id = ws.content_id
                    WHERE c.type IN ('series', 'miniseries', 'short_series')
                    GROUP BY w.content_id
                    HAVING MAX(ws.season_number) >= c.num_seasons
                )
            """)
            
            # Also remove fully watched movies
            cursor.execute("""
                DELETE FROM user_wishlist
                WHERE content_id IN (
                    SELECT w.content_id
                    FROM user_wishlist w
                    JOIN content c ON w.content_id = c.content_id
                    JOIN user_watched_movies wm ON c.content_id = wm.content_id
                    WHERE c.type IN ('movie', 'tv_movie', 'special', 'short_film')
                )
            """)
            
            deleted = cursor.rowcount
            # ALWAYS commit to release locks, even if nothing deleted
            self.connection.commit()
            if deleted > 0:
                logging.info(f"Auto-removed {deleted} completed items from wishlist")
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing wishlist: {e}")
            return [f"Error viewing wishlist: {str(e)}"]


    def _handle_add_watched(self, command: str) -> List[str]:
        """Handle add watched movie/series command using new structure."""
        try:
            logging.info(f"Processing add watched command: {command}")
            
            # Check for ID-based command (no /movies/ or /series/)
            if 'id*' in command and '/movies/' not in command and '/series/' not in command:
                # Extract ID to determine content type
                parts = command.split('/')
                content_id = None
                for part in parts:
                    if part.startswith('id*'):
                        content_id = part.split('*', 1)[1]
                        break
                
                if not content_id:
                    return ["Could not extract content ID from command"]
                
                # Query database for content type
                cursor = self.connection.cursor()
                cursor.execute("SELECT type FROM content WHERE content_id = ?", (content_id,))
                result = cursor.fetchone()
                
                if not result:
                    return [f"Content ID {content_id} not found in database"]
                
                content_type = result[0]
                
                # Inject type into command for proper routing
                if content_type == 'movie':
                    # Insert /movies/ after id*...
                    command = command.replace(f'id*{content_id}', f'id*{content_id}/movies')
                    logging.info(f"ID-based movie detected, routed: {command}")
                    return self._handle_add_watched_movie(command)
                else:  # series
                    # Insert /series/ after id*...
                    command = command.replace(f'id*{content_id}', f'id*{content_id}/series')
                    logging.info(f"ID-based series detected, routed: {command}")
                    return self._handle_add_watched_series(command)
            
            # Traditional routing
            if '/movies/' in command:
                return self._handle_add_watched_movie(command)
            elif '/series/' in command:
                return self._handle_add_watched_series(command)
            else:
                return ["Specify content type: add/watched/t*title/movies/... or add/watched/t*title/series/..."]
            
        except Exception as e:
            logging.error(f"Error in add watched: {e}")
            return [f"Error adding watched record: {str(e)}"]
    
    def _handle_add_watched_movie(self, command: str) -> List[str]:
        """Handle adding a watched movie with schema compatibility fix."""
        try:
            # Parse: add/watched/t*title/movies/y*year[/date*ddmmyyyy][/rating*N]
            parts = command.split('/')
            
            # Find movies index
            movies_idx = parts.index('movies')
            
            # Extract filters before 'movies'
            filter_parts = parts[2:movies_idx]
            
            # Add 'movies' as a filter
            filter_parts.append('movies')
            
            # Find year and everything after
            remaining = parts[movies_idx + 1:]
            
            # Extract year, date, and rating
            date_val = None
            rating = None
            
            for part in remaining:
                if part.startswith('y*') or part.startswith('ya*'):
                    filter_parts.append(part)
                elif part.startswith('date*'):
                    date_val = part.split('*')[1]
                elif part.startswith('rating*'):
                    try:
                        rating = int(part.split('*')[1])
                        if not (1 <= rating <= 10):
                            return ["Rating must be between 1 and 10"]
                    except ValueError:
                        return ["Invalid rating format"]
            
            # Parse filters
            filters_str = '/'.join(filter_parts)
            filters = self._parse_filters(filters_str)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                return ["No movie found matching your criteria"]
            elif len(matching_content) > 1:
                return ["Multiple matches found. Please be more specific"]
            
            content = matching_content[0]
            
            if content['type'] != 'movie':
                return [f"{content['title']} is a series. Use add/watched/t*title/series/... instead"]
            
            # Convert date if provided, otherwise use current date (schema requires NOT NULL)
            if date_val:
                watched_date = self._parse_user_date(date_val)
                if not watched_date:
                    return [f"Invalid date format: {date_val}. Use ddmmyyyy"]
            else:
                # Use current date if not provided (schema requires date_watched NOT NULL)
                watched_date = datetime.now().strftime('%Y-%m-%d')
            
            # Add to watched movies
            cursor = self.connection.cursor()
            
            cursor.execute('''
                INSERT INTO user_watched_movies (content_id, date_watched, personal_rating)
                VALUES (?, ?, ?)
            ''', (content['content_id'], watched_date, rating))
            
            self.connection.commit()
            
            logging.info(f"Added watched record for {content['title']}")
            
            # Return updated content display
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error adding watched movie: {e}")
            return [f"Error adding watched movie: {str(e)}"]
    
    def _handle_add_watched_series(self, command: str) -> List[str]:
        """Handle adding watched series seasons with per-season database design."""
        try:
            # Parse: add/watched/t*title/series/y*year/*season[/date*ddmmyyyy][/rating*N]
            parts = command.split('/')
            
            # Find series index
            series_idx = parts.index('series')
            
            # Extract filters before 'series'
            filter_parts = parts[2:series_idx]
            filter_parts.append('series')
            
            # Find the rest
            remaining = parts[series_idx + 1:]
            
            # Extract year, seasons, date, and rating
            # CRITICAL: Process in specific order to avoid conflicts
            seasons_str = None
            date_val = None
            rating = None
            
            # First pass: collect year filters
            for part in remaining:
                if part.startswith('y*') or part.startswith('ya*'):
                    filter_parts.append(part)
            
            # Second pass: extract date, rating, and seasons in correct order
            for part in remaining:
                if part.startswith('date*'):
                    date_val = part.split('*', 1)[1]
                elif part.startswith('rating*'):
                    try:
                        rating = int(part.split('*', 1)[1])
                        if not (1 <= rating <= 10):
                            return ["Rating must be between 1 and 10"]
                    except ValueError:
                        return ["Invalid rating format"]
                elif part.startswith('*') and not part.startswith(('date*', 'rating*', 'y*', 'ya*')):
                    seasons_str = part[1:]  # Season marker
            
            if not seasons_str:
                return ["Season number required. Use: /*1 or /*1-3"]
            
            # Parse filters
            filters_str = '/'.join(filter_parts)
            filters = self._parse_filters(filters_str)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                return ["No series found matching your criteria"]
            elif len(matching_content) > 1:
                return ["Multiple matches found. Please be more specific"]
            
            content = matching_content[0]
            
            if content['type'] != 'series':
                return [f"{content['title']} is a movie. Use add/watched/t*title/movies/... instead"]
            
            # Convert date if provided
            watched_date = None
            if date_val:
                watched_date = self._parse_user_date(date_val)
                if not watched_date:
                    return [f"Invalid date format: {date_val}. Use ddmmyyyy"]
            
            # Parse season range and insert individual records
            cursor = self.connection.cursor()
            seasons_to_add = self._parse_season_range(seasons_str)
            
            for season_num in seasons_to_add:
                # Insert or update individual season record
                cursor.execute('''
                    INSERT OR REPLACE INTO user_watched_series 
                    (content_id, season_number, date_completed, personal_rating, status)
                    VALUES (?, ?, ?, ?, 'completed')
                ''', (content['content_id'], season_num, watched_date, rating))
            
            self.connection.commit()
            
            logging.info(f"Added watched seasons {seasons_str} for {content['title']}")
            
            # Return updated content display
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error adding watched series: {e}")
            return [f"Error adding watched series: {str(e)}"]
    
    def _parse_season_range(self, seasons_str: str) -> List[int]:
        """Parse season string like '1-3' or '5' into list of season numbers."""
        seasons = []
        try:
            if '-' in seasons_str:
                start, end = map(int, seasons_str.split('-'))
                seasons = list(range(start, end + 1))
            else:
                seasons = [int(seasons_str)]
        except ValueError:
            logging.error(f"Invalid season format: {seasons_str}")
        return seasons
    

    def _get_tmdb_season_count(self, content_id: str) -> Optional[int]:
        """
        Query TMDB API for current season count of a series.
        
        Args:
            content_id: IMDb content ID (tt1234567)
            
        Returns:
            int: Number of seasons from TMDB, or None if unavailable
        """
        try:
            # Get TMDB ID from database using content_id
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT tmdb_id FROM content 
                WHERE content_id = ? AND type IN ('series', 'miniseries', 'short_series')
            """, (content_id,))
            
            result = cursor.fetchone()
            if not result or not result[0]:
                logging.debug(f"No TMDB ID found for {content_id}")
                return None
            
            tmdb_id = result[0]
            
            # Query TMDB API
            api_key = "8246ff0894371c847cc315c3e4369eeb"
            endpoint = f"https://api.themoviedb.org/3/tv/{tmdb_id}"
            
            response = requests.get(
                endpoint,
                params={'api_key': api_key, 'language': 'en-US'},
                timeout=10
            )
            
            if response.status_code != 200:
                logging.warning(f"TMDB API returned {response.status_code} for {content_id}")
                return None
            
            data = response.json()
            season_count = data.get('number_of_seasons', 0)
            
            if season_count > 0:
                logging.debug(f"TMDB reports {season_count} seasons for {content_id}")
                return season_count
            else:
                logging.warning(f"TMDB returned 0 seasons for {content_id}")
                return None
            
        except requests.RequestException as e:
            logging.error(f"TMDB API request failed for {content_id}: {e}")
            return None
        except Exception as e:
            logging.error(f"Error querying TMDB for {content_id}: {e}")
            return None

    def _handle_delete_watched(self, command: str) -> List[str]:
        """Handle delete watched records with new format."""
        try:
            # Check for ID-based command (no /movies/ or /series/)
            if 'id*' in command and '/movies/' not in command and '/series/' not in command:
                # Extract ID to determine content type
                parts = command.split('/')
                content_id = None
                for part in parts:
                    if part.startswith('id*'):
                        content_id = part.split('*', 1)[1]
                        break
                
                if not content_id:
                    return ['Could not extract content ID from command']
                
                # Query database for content type
                cursor = self.connection.cursor()
                cursor.execute('SELECT type FROM content WHERE content_id = ?', (content_id,))
                result = cursor.fetchone()
                
                if not result:
                    return [f'Content ID {content_id} not found in database']
                
                content_type = result[0]
                
                # Inject type into command for proper routing
                if content_type == 'movie':
                    command = command.replace(f'id*{content_id}', f'id*{content_id}/movies')
                    logging.info(f'ID-based movie delete, routed: {command}')
                    return self._handle_delete_watched_movie(command)
                else:  # series
                    command = command.replace(f'id*{content_id}', f'id*{content_id}/series')
                    logging.info(f'ID-based series delete, routed: {command}')
                    return self._handle_delete_watched_series(command)
            
            # Traditional routing
            if '/movies/' in command:
                return self._handle_delete_watched_movie(command)
            elif '/series/' in command:
                return self._handle_delete_watched_series(command)
            else:
                return ["Specify type: del/watched/t*title/movies/... or del/watched/t*title/series/..."]
            
        except Exception as e:
            logging.error(f"Error deleting watched record: {e}")
            return [f"Error deleting watched record: {str(e)}"]
    
    def _handle_delete_watched_movie(self, command: str) -> List[str]:
        """Handle deleting watched movie records."""
        try:
            # Parse: del/watched/t*title/movies/y*year[/date*ddmmyyyy]
            parts = command.split('/')
            movies_idx = parts.index('movies')
            
            # Extract filters
            filter_parts = parts[2:movies_idx]
            filter_parts.append('movies')
            
            # Check for specific date
            specific_date = None
            for part in parts[movies_idx + 1:]:
                if part.startswith('y*') or part.startswith('ya*'):
                    filter_parts.append(part)
                elif part.startswith('date*'):
                    date_str = part.split('*')[1]
                    specific_date = self._parse_user_date(date_str)
                    if not specific_date:
                        return [f"Invalid date format: {date_str}"]
            
            # Parse filters
            filters_str = '/'.join(filter_parts)
            filters = self._parse_filters(filters_str)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) != 1:
                return ["Must specify exactly one movie"]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            if specific_date:
                # Delete specific watch record
                cursor.execute('''
                    DELETE FROM user_watched_movies 
                    WHERE content_id = ? AND date_watched = ?
                ''', (content['content_id'], specific_date))
            else:
                # Delete all watch records for this movie
                cursor.execute('''
                    DELETE FROM user_watched_movies 
                    WHERE content_id = ?
                ''', (content['content_id'],))
            
            if cursor.rowcount == 0:
                return ["No watched records found to delete"]
            
            self.connection.commit()
            
            logging.info(f"Deleted watched records for {content['title']}")
            
            # Return updated content display
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error deleting watched movie: {e}")
            return [f"Error deleting watched movie: {str(e)}"]
    
    def _handle_delete_watched_series(self, command: str) -> List[str]:
        """Handle deleting watched series records with per-season database design."""
        try:
            # Parse: del/watched/t*title/series/y*year[/*season or /all]
            parts = command.split('/')
            series_idx = parts.index('series')
            
            # Extract filters
            filter_parts = parts[2:series_idx]
            filter_parts.append('series')
            
            # Check for season or all
            delete_all = False
            seasons_to_delete = None
            
            for part in parts[series_idx + 1:]:
                if part.startswith('y*') or part.startswith('ya*'):
                    filter_parts.append(part)
                elif part == 'all':
                    delete_all = True
                elif part.startswith('*'):
                    seasons_to_delete = part[1:]
            
            # Parse filters
            filters_str = '/'.join(filter_parts)
            filters = self._parse_filters(filters_str)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) != 1:
                return ["Must specify exactly one series"]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            if delete_all:
                # Delete all season records
                cursor.execute('''
                    DELETE FROM user_watched_series 
                    WHERE content_id = ?
                ''', (content['content_id'],))
            elif seasons_to_delete:
                # Delete specific seasons
                seasons = self._parse_season_range(seasons_to_delete)
                for season_num in seasons:
                    cursor.execute('''
                        DELETE FROM user_watched_series 
                        WHERE content_id = ? AND season_number = ?
                    ''', (content['content_id'], season_num))
            else:
                return ["Specify seasons to delete (/*1) or use /all"]
            
            if cursor.rowcount == 0:
                return ["No watched records found to delete"]
            
            self.connection.commit()
            
            logging.info(f"Deleted watched records for {content['title']}")
            
            # Return updated content display
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error deleting watched series: {e}")
            return [f"Error deleting watched series: {str(e)}"]
    
    def _handle_view_watched_movies(self) -> List[str]:
        """Handle viewing all watched movies."""
        try:
            cursor = self.connection.cursor()
            
            cursor.execute('''
                SELECT c.content_id, c.title, c.type, c.year, c.runtime, c.rating, c.votes, c.synopsis,
                       w.date_watched, w.personal_rating, c.end_year, c.num_seasons
                FROM user_watched_movies w
                JOIN content c ON w.content_id = c.content_id
                ORDER BY w.date_watched DESC
            ''')
            
            results = cursor.fetchall()
            
            if not results:
                return ["No watched movies found"]
            
            output = ["WATCHED MOVIES:", ""]
            
            for row in results:
                content_dict = {
                    'content_id': row[0],
                    'title': row[1],
                    'type': row[2],
                    'year': row[3],
                    'runtime': row[4],
                    'rating': row[5],
                    'votes': row[6],
                    'synopsis': row[7],
                    'end_year': row[10],
                    'num_seasons': row[11]
                }
                
                formatted = self._format_movie_result(content_dict, watched_list_mode=True)
                
                # Add watch info
                watch_info = []
                if row[8]:  # date_watched
                    date_str = self._format_display_date(row[8])
                    watch_info.append(f"Watched: {date_str}")
                
                if row[9]:  # personal_rating
                    watch_info.append(f"Your rating: {row[9]}/10")
                
                if watch_info:
                    formatted.append(f"    Watch Info: {' | '.join(watch_info)}")
                
                output.extend(formatted)
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing watched movies: {e}")
            return [f"Error viewing watched movies: {str(e)}"]
    
    def _handle_view_watched_series(self) -> List[str]:
        """Handle viewing all watched series with per-season aggregation."""
        try:
            cursor = self.connection.cursor()
            
            # Get all watched series with aggregated season info
            # Order by completion status: watching first, complete last
            cursor.execute('''
                SELECT DISTINCT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons,
                       c.runtime, c.rating, c.votes, c.synopsis,
                       MAX(w.season_number) as max_watched_season
                FROM user_watched_series w
                JOIN content c ON w.content_id = c.content_id
                GROUP BY c.content_id
                ORDER BY 
                    CASE 
                        WHEN MAX(w.season_number) >= c.num_seasons THEN 1 
                        ELSE 0 
                    END,
                    c.title
            ''')
            
            results = cursor.fetchall()
            
            if not results:
                return ["No watched series found"]
            
            output = ["WATCHED SERIES:", ""]
            
            for row in results:
                content_dict = {
                    'content_id': row[0],
                    'title': row[1],
                    'type': row[2],
                    'year': row[3],
                    'end_year': row[4],
                    'num_seasons': row[5],
                    'runtime': row[6],
                    'rating': row[7],
                    'votes': row[8],
                    'synopsis': row[9]
                }
                
                formatted = self._format_movie_result(content_dict, watched_list_mode=True)
                
                # Get aggregated season info and ratings
                cursor.execute('''
                    SELECT season_number, personal_rating, date_completed, status
                    FROM user_watched_series
                    WHERE content_id = ?
                    ORDER BY season_number
                ''', (row[0],))
                
                season_rows = cursor.fetchall()
                
                if season_rows:
                    # Aggregate seasons into range string
                    seasons = [s[0] for s in season_rows]
                    seasons_str = self._seasons_list_to_range(seasons)
                    formatted.append(f"    Seasons Watched: {seasons_str}")
                    
                    # Show average rating if any seasons have ratings
                    ratings = [s[1] for s in season_rows if s[1] is not None]
                    if ratings:
                        avg_rating = sum(ratings) / len(ratings)
                        formatted.append(f"    Your Rating: {avg_rating:.1f}/10 (avg across {len(ratings)} seasons)")
                    
                    # Show latest watch date
                    dates = [s[2] for s in season_rows if s[2] is not None]
                    if dates:
                        latest_date = max(dates)
                        formatted.append(f"    Last Watched: {self._format_display_date(latest_date)}")
                
                output.extend(formatted)
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing watched series: {e}")
            return [f"Error viewing watched series: {str(e)}"]
    
    def _handle_view_plex(self, content_type_filter: Optional[str] = None) -> List[str]:
        """
        Handle viewing all content on Plex.
        
        Args:
            content_type_filter: Optional filter for 'movie' or 'series'
        
        Returns:
            List of formatted result strings
        """
        try:
            cursor = self.connection.cursor()
            
            # Build query based on content type filter
            if content_type_filter == 'movie':
                type_condition = "AND c.type IN ('movie', 'tv_movie', 'special', 'short_film')"
                header = "PLEX MOVIES:"
            elif content_type_filter == 'series':
                type_condition = "AND c.type IN ('series', 'miniseries', 'short_series')"
                header = "PLEX SERIES:"
            else:
                type_condition = ""
                header = "ALL PLEX CONTENT:"
            
            query = f'''
                SELECT c.content_id, c.title, c.type, c.year, c.runtime, c.rating, c.votes, 
                       c.synopsis, c.end_year, c.num_seasons
                FROM user_plex p
                JOIN content c ON p.content_id = c.content_id
                WHERE 1=1 {type_condition}
                ORDER BY c.rating DESC, c.title ASC
            '''
            
            cursor.execute(query)
            results = cursor.fetchall()
            
            if not results:
                if content_type_filter == 'movie':
                    return ["No movies found on Plex"]
                elif content_type_filter == 'series':
                    return ["No series found on Plex"]
                else:
                    return ["No content found on Plex"]
            
            output = [header, f"Total: {len(results)} items", ""]
            
            for row in results:
                content_dict = {
                    'content_id': row[0],
                    'title': row[1],
                    'type': row[2],
                    'year': row[3],
                    'runtime': row[4],
                    'rating': row[5],
                    'votes': row[6],
                    'synopsis': row[7],
                    'end_year': row[8],
                    'num_seasons': row[9]
                }
                
                formatted = self._format_movie_result(content_dict)
                output.extend(formatted)
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing plex content: {e}")
            return [f"Error viewing plex content: {str(e)}"]
    
    def _handle_view_currently_watching(self) -> List[str]:
        """Handle viewing currently watching series."""
        # For now, just show all watched series
        return self._handle_view_watched_series()
    
    def _handle_view_watch_next(self) -> List[str]:
        """Handle viewing wishlist sorted by priority (watch next)."""
        return self._handle_view_wishlist(None)  # Show all, sorted by priority
    
    def _handle_personal_stats(self) -> List[str]:
        """Handle personal watching statistics."""
        try:
            cursor = self.connection.cursor()
            stats = ["PERSONAL WATCHING STATISTICS", "=" * 50, ""]
            
            # Wishlist stats
            cursor.execute("SELECT COUNT(*), AVG(priority) FROM user_wishlist")
            wishlist_count, avg_priority = cursor.fetchone()
            stats.append(f"Wishlist: {wishlist_count or 0} items")
            if avg_priority:
                stats.append(f"  Average Priority: {avg_priority:.1f}")
            
            # High priority items
            cursor.execute("SELECT COUNT(*) FROM user_wishlist WHERE priority >= 8")
            high_priority = cursor.fetchone()[0]
            if high_priority:
                stats.append(f"  High Priority (8+): {high_priority} items")
            
            stats.append("")
            
            # Movies watched stats
            cursor.execute("SELECT COUNT(DISTINCT content_id) FROM user_watched_movies")
            unique_movies = cursor.fetchone()[0]
            stats.append(f"Movies Watched: {unique_movies or 0}")
            
            # Movies with ratings
            cursor.execute("SELECT AVG(personal_rating) FROM user_watched_movies WHERE personal_rating IS NOT NULL")
            avg_movie_rating = cursor.fetchone()[0]
            if avg_movie_rating:
                stats.append(f"  Average Rating: {avg_movie_rating:.1f}/10")
            
            stats.append("")
            
            # Series stats
            cursor.execute("SELECT COUNT(DISTINCT content_id) FROM user_watched_series")
            unique_series = cursor.fetchone()[0]
            stats.append(f"Series Tracked: {unique_series or 0}")
            
            # Total seasons watched
            cursor.execute("SELECT COUNT(*) FROM user_watched_series")
            total_seasons = cursor.fetchone()[0]
            
            if total_seasons:
                stats.append(f"  Total Seasons Watched: {total_seasons}")
            
            stats.append("")
            
            # Notes stats
            cursor.execute("SELECT COUNT(*) FROM user_notes")
            notes_count = cursor.fetchone()[0]
            stats.append(f"Personal Notes: {notes_count or 0}")
            
            return stats
            
        except Exception as e:
            logging.error(f"Error getting personal stats: {e}")
            return [f"Error getting personal statistics: {str(e)}"]

    def _handle_specials_list(self) -> List[str]:
        """
        Handle print/specials command - show high-rated content from special categories.
        Displays tv_movie, special, and short_film content with high ratings.
        Shows w* indicator for items already in wishlist.
        """
        try:
            cursor = self.connection.cursor()
            output = ["SPECIAL CATEGORY CONTENT (High-Rated)", "=" * 100, ""]
            
            # Get all wishlist content IDs for quick lookup
            cursor.execute("SELECT content_id FROM user_wishlist")
            wishlist_ids = {row[0] for row in cursor.fetchall()}
            
            # Helper function to format row with title wrapping and wishlist indicator
            def format_row(content_id, title, year, rating, votes):
                year_str = str(year) if year else 'N/A'
                title_width = 55
                
                # Check if in wishlist
                wishlist_indicator = " w*" if content_id in wishlist_ids else ""
                
                # First line with truncated or full title
                if len(title) <= title_width:
                    return [f"{content_id:<15} {title:<{title_width}} {year_str:<6} {rating:.1f}      {votes:,}{wishlist_indicator}"]
                else:
                    # Title needs wrapping
                    lines = []
                    # First line with first part of title
                    lines.append(f"{content_id:<15} {title[:title_width]:<{title_width}} {year_str:<6} {rating:.1f}      {votes:,}{wishlist_indicator}")
                    # Second line with remainder of title (indented to align under title column)
                    remainder = title[title_width:]
                    lines.append(f"{'':<15} {remainder}")
                    return lines
            
            # TV Movies
            output.append("TV MOVIES")
            output.append("-" * 100)
            cursor.execute("""
                SELECT content_id, title, year, rating, votes
                FROM content
                WHERE type = 'tv_movie'
                AND rating >= 7.5
                AND votes >= 1000
                ORDER BY rating DESC, votes DESC
                LIMIT 10
            """)
            tv_movies = cursor.fetchall()
            
            if tv_movies:
                output.append(f"{'ID':<15} {'Title':<55} {'Year':<6} {'Rating':<8} {'Votes'}")
                output.append("-" * 100)
                for content_id, title, year, rating, votes in tv_movies:
                    output.extend(format_row(content_id, title, year, rating, votes))
            else:
                output.append("No TV movies found with rating >= 7.5 and 1000+ votes")
            
            output.append("")
            output.append("")
            
            # Specials
            output.append("SPECIALS")
            output.append("-" * 100)
            cursor.execute("""
                SELECT content_id, title, year, rating, votes
                FROM content
                WHERE type = 'special'
                AND rating >= 7.5
                AND votes >= 1000
                ORDER BY rating DESC, votes DESC
                LIMIT 10
            """)
            specials = cursor.fetchall()
            
            if specials:
                output.append(f"{'ID':<15} {'Title':<55} {'Year':<6} {'Rating':<8} {'Votes'}")
                output.append("-" * 100)
                for content_id, title, year, rating, votes in specials:
                    output.extend(format_row(content_id, title, year, rating, votes))
            else:
                output.append("No specials found with rating >= 7.5 and 1000+ votes")
            
            output.append("")
            output.append("")
            
            # Short Films
            output.append("SHORT FILMS")
            output.append("-" * 100)
            cursor.execute("""
                SELECT content_id, title, year, rating, votes
                FROM content
                WHERE type = 'short_film'
                AND rating >= 7.5
                AND votes >= 5000
                ORDER BY rating DESC, votes DESC
                LIMIT 10
            """)
            short_films = cursor.fetchall()
            
            if short_films:
                output.append(f"{'ID':<15} {'Title':<55} {'Year':<6} {'Rating':<8} {'Votes'}")
                output.append("-" * 100)
                for content_id, title, year, rating, votes in short_films:
                    output.extend(format_row(content_id, title, year, rating, votes))
            else:
                output.append("No short films found with rating >= 7.5 and 5000+ votes")
            
            return output
            
        except Exception as e:
            logging.error(f"Error getting specials list: {e}")
            return [f"Error getting special category content: {str(e)}"]



    def _handle_imdb_error(self) -> List[str]:
        """
        Return helpful error when user tries to use IMDb commands.
        IMDb has no public API - suggest TMDB instead.
        """
        return [
            "IMDb API NOT AVAILABLE",
            "=" * 80,
            "",
            "IMDb does not provide a free public API.",
            "",
            "✓ Use TMDB instead (same commands, replace 'imdb' with 'tmdb'):",
            "",
            "Actor Search:",
            "  print/tmdb/a*kate mulgrew      - Exact actor search",
            "  print/tmdb/a*mulgrew*          - Wildcard actor search",
            "",
            "Title Search:",
            "  print/tmdb/t*justified         - Exact title search",
            "  print/tmdb/t*justified*        - Wildcard title search",
            "",
            "Similar Content:",
            "  print/tmdb/similar/t*justified - Get similar titles",
            "",
            "TMDB provides comprehensive data from The Movie Database.",
        ]

    def _handle_recommend(self, command: str) -> List[str]:
        """
        Handle TMDB API commands by calling external recommendations.py script.
        
        Command format: print/tmdb/similar/t*title[/other filters]
        
        Examples:
            print/tmdb/similar/t*breaking bad
            print/tmdb/similar/t*justified/series
            print/tmdb/similar/t*inception/y*2010/movies
        
        Returns:
            List[str]: Formatted recommendation results or error messages
        """
        try:
            # Extract filter portion: everything after "print/tmdb/"
            filter_part = command[11:]  # Remove "print/tmdb/" prefix
            
            if not filter_part.strip():
                return ["Invalid format. Use: print/tmdb/similar/t*title or print/tmdb/similar/t*title/filters"]
            
            # Validate TMDB command type - accept a*, t*, or similar/
            if not (filter_part.startswith('a*') or 
                    filter_part.startswith('t*') or 
                    filter_part.startswith('similar/')):
                return [
                    "Invalid TMDB command. Supported formats:",
                    "  print/tmdb/a*[actor]          - Actor search",
                    "  print/tmdb/a*[actor]*         - Wildcard actor search",
                    "  print/tmdb/t*[title]          - Title search",
                    "  print/tmdb/t*[title]*         - Wildcard title search",
                    "  print/tmdb/similar/t*[title]  - Similar content",
                    "",
                    "Examples:",
                    "  print/tmdb/a*kate mulgrew",
                    "  print/tmdb/t*justified*",
                    "  print/tmdb/similar/t*justified/series"
                ]
            
            # Construct path to external recommendations script
            db_folder = os.path.dirname(self.db_path)
            parent_folder = os.path.dirname(db_folder)
            script_path = os.path.join(parent_folder, 'recommendations.py')
            
            logging.info(f"Calling TMDB recommendations script with filters: {filter_part}")
            logging.debug(f"Script path: {script_path}")
            
            # Check if script exists
            if not os.path.exists(script_path):
                return [
                    "Recommendations script not found.",
                    f"Expected location: {script_path}",
                    "",
                    "The TMDB feature requires recommendations.py to be installed.",
                    "Contact system administrator or check installation."
                ]
            
            # Call external script with timeout
            result = subprocess.run(
                [sys.executable, script_path, filter_part],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=30,
                cwd=parent_folder
            )
            
            # Process results
            if result.returncode == 0:
                if result.stdout and result.stdout.strip():
                    output_lines = result.stdout.strip().split('\n')
                    if output_lines and output_lines[0]:
                        logging.info(f"TMDB recommendations returned {len(output_lines)} lines")
                        return output_lines
                return ["No recommendations returned from TMDB (empty response)"]
            else:
                error_msg = result.stderr.strip() if result.stderr else "Unknown error"
                logging.error(f"TMDB recommendations script failed: {error_msg}")
                return [
                    "TMDB lookup failed:",
                    error_msg,
                    "",
                    "Check that recommendations.py is properly configured with TMDB API access"
                ]
                
        except subprocess.TimeoutExpired:
            logging.error("TMDB recommendations script timeout")
            return [
                "TMDB lookup timed out (30s limit exceeded)",
                "The TMDB service may be slow or unavailable"
            ]
        except Exception as e:
            logging.error(f"TMDB recommendation error: {e}")
            if VERBOSE_DEBUG:
                return [
                    f"Failed to get TMDB recommendations: {str(e)}",
                    "Check log file for detailed error information"
                ]
            return [f"Error getting TMDB recommendations: {str(e)}"]

    def _handle_view_investigate(self) -> List[str]:
        """Handle view investigate marked items."""
        try:
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT c.content_id, c.title, c.type, c.year, c.end_year, c.num_seasons,
                       c.runtime, c.rating, c.votes, c.synopsis
                FROM user_investigate i
                JOIN content c ON i.content_id = c.content_id
                ORDER BY i.date_added DESC
            """)
            results = cursor.fetchall()
            if not results:
                return ["No items marked for investigation"]
            output = ["ITEMS MARKED FOR INVESTIGATION (🔍)", "=" * 80, ""]
            for row in results:
                content_dict = {
                    'content_id': row[0], 'title': row[1], 'type': row[2],
                    'year': row[3], 'end_year': row[4], 'num_seasons': row[5],
                    'runtime': row[6], 'rating': row[7], 'votes': row[8], 'synopsis': row[9]
                }
                formatted = self._format_movie_result(content_dict)
                output.extend(formatted)
            output.append("")
            output.append(f"Total: {len(results)} items marked")
            return output
        except Exception as e:
            logging.error(f"Error viewing investigate items: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_add_investigate(self, command: str) -> List[str]:
        """Handle add/edit investigate (flexible format with /inv)."""
        try:
            content_id = None
            parts = command.split('/')
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            if not content_id:
                return ["Content ID required. Use: add/inv/id*[ID] or add/id*[ID]/inv"]
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT content_id, title, type, year, end_year, num_seasons,
                       runtime, rating, votes, synopsis
                FROM content WHERE content_id = ?
            """, (content_id,))
            content = cursor.fetchone()
            if not content:
                return [f"Content ID {content_id} not found"]
            cursor.execute('SELECT COUNT(*) FROM user_investigate WHERE content_id = ?', (content_id,))
            if cursor.fetchone()[0] > 0:
                return [f"Content already marked for investigation"]
            cursor.execute("""
                INSERT INTO user_investigate (content_id, date_added)
                VALUES (?, CURRENT_TIMESTAMP)
            """, (content_id,))
            self.connection.commit()
            logging.info(f"Added investigate mark for {content['title']}")
            return self._refresh_content_display(content, [])
        except Exception as e:
            logging.error(f"Error adding investigate mark: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_delete_investigate(self, command: str) -> List[str]:
        """Handle delete investigate (flexible format with /inv)."""
        try:
            content_id = None
            parts = command.split('/')
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            if not content_id:
                return ["Content ID required. Use: del/inv/id*[ID] or del/id*[ID]/inv"]
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT content_id, title, type, year, end_year, num_seasons,
                       runtime, rating, votes, synopsis
                FROM content WHERE content_id = ?
            """, (content_id,))
            content = cursor.fetchone()
            if not content:
                return [f"Content ID {content_id} not found"]
            cursor.execute('DELETE FROM user_investigate WHERE content_id = ?', (content_id,))
            if cursor.rowcount == 0:
                return ["Content not marked for investigation"]
            self.connection.commit()
            logging.info(f"Removed investigate mark for {content['title']}")
            return self._refresh_content_display(content, [])
        except Exception as e:
            logging.error(f"Error removing investigate mark: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_add_dislike(self, command: str) -> List[str]:
        """Handle add/edit dislike command."""
        try:
            if not (command.startswith('add/id*') or command.startswith('edit/id*')):
                return ["Invalid format. Use: add/id*[ID]/dislike or edit/id*[ID]/dislike"]
            if '/dislike' not in command:
                return ["Invalid format. Use: add/id*[ID]/dislike or edit/id*[ID]/dislike"]
            parts = command.split('/')
            content_id = None
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            if not content_id:
                return ["Content ID required"]
            cursor = self.connection.cursor()
            cursor.execute('''SELECT content_id, title, type, year, end_year, num_seasons, runtime, rating, votes, synopsis FROM content WHERE content_id = ?''', (content_id,))
            content = cursor.fetchone()
            if not content:
                return [f"Content ID {content_id} not found"]
            cursor.execute('SELECT COUNT(*) FROM user_dislikes WHERE content_id = ?', (content_id,))
            if cursor.fetchone()[0] > 0:
                return [f"Content already disliked"]
            cursor.execute('''INSERT INTO user_dislikes (content_id, date_added) VALUES (?, CURRENT_TIMESTAMP)''', (content_id,))
            self.connection.commit()
            logging.info(f"Added dislike for {content['title']}")
            return self._refresh_content_display(content, [])
        except Exception as e:
            logging.error(f"Error adding dislike: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_edit_dislike(self, command: str) -> List[str]:
        """Handle edit dislike (alias for add)."""
        return self._handle_add_dislike(command)
    
    def _handle_delete_dislike(self, command: str) -> List[str]:
        """Handle delete dislike command."""
        try:
            if not command.startswith('del/id*'):
                return ["Invalid format. Use: del/id*[ID]/dislike"]
            if '/dislike' not in command:
                return ["Invalid format. Use: del/id*[ID]/dislike"]
            parts = command.split('/')
            content_id = None
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            if not content_id:
                return ["Content ID required"]
            cursor = self.connection.cursor()
            cursor.execute('''SELECT content_id, title, type, year, end_year, num_seasons, runtime, rating, votes, synopsis FROM content WHERE content_id = ?''', (content_id,))
            content = cursor.fetchone()
            if not content:
                return [f"Content ID {content_id} not found"]
            cursor.execute('DELETE FROM user_dislikes WHERE content_id = ?', (content_id,))
            if cursor.rowcount == 0:
                return ["Content not in dislikes list"]
            self.connection.commit()
            logging.info(f"Removed dislike for {content['title']}")
            return self._refresh_content_display(content, [])
        except Exception as e:
            logging.error(f"Error removing dislike: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_add_plex(self, command: str) -> List[str]:
        """Handle add/edit plex command."""
        try:
            if not (command.startswith('add/id*') or command.startswith('edit/id*')):
                return ["Invalid format. Use: add/id*[ID]/plex or edit/id*[ID]/plex"]
            if '/plex' not in command:
                return ["Invalid format. Use: add/id*[ID]/plex or edit/id*[ID]/plex"]
            
            parts = command.split('/')
            content_id = None
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            
            if not content_id:
                return ["Content ID required"]
            
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT content_id, title, type, year, end_year, num_seasons, runtime, rating, votes, synopsis 
                FROM content WHERE content_id = ?
            """, (content_id,))
            content = cursor.fetchone()
            
            if not content:
                return [f"Content ID {content_id} not found"]
            
            cursor.execute('SELECT COUNT(*) FROM user_plex WHERE content_id = ?', (content_id,))
            if cursor.fetchone()[0] > 0:
                return [f"Content already marked as on Plex"]
            
            cursor.execute("""
                INSERT INTO user_plex (content_id, date_added) 
                VALUES (?, CURRENT_TIMESTAMP)
            """, (content_id,))
            self.connection.commit()
            
            logging.info(f"Added Plex status for {content['title']}")
            
            # CRITICAL FIX: Return updated scan results, preserving filter context
            # Access stored filter from worker's command_context equivalent
            stored_filter = self.last_scan_filter
            return self._handle_scan_plex(content_type_filter=stored_filter)
        except Exception as e:
            logging.error(f"Error adding plex status: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_delete_plex(self, command: str) -> List[str]:
        """Handle delete plex command."""
        try:
            if not command.startswith('del/id*'):
                return ["Invalid format. Use: del/id*[ID]/plex"]
            if '/plex' not in command:
                return ["Invalid format. Use: del/id*[ID]/plex"]
            
            parts = command.split('/')
            content_id = None
            for p in parts:
                if p.startswith('id*'):
                    content_id = p.split('*', 1)[1]
                    break
            
            if not content_id:
                return ["Content ID required"]
            
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT content_id, title, type, year, end_year, num_seasons, runtime, rating, votes, synopsis 
                FROM content WHERE content_id = ?
            """, (content_id,))
            content = cursor.fetchone()
            
            if not content:
                return [f"Content ID {content_id} not found"]
            
            cursor.execute('DELETE FROM user_plex WHERE content_id = ?', (content_id,))
            if cursor.rowcount == 0:
                return ["Content not marked as on Plex"]
            
            self.connection.commit()
            logging.info(f"Removed Plex status for {content['title']}")
            
            # CRITICAL FIX: Return updated scan results, preserving filter context
            stored_filter = self.last_scan_filter
            return self._handle_scan_plex(content_type_filter=stored_filter)
        except Exception as e:
            logging.error(f"Error removing plex status: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_config_plex(self) -> List[str]:
        """Handle config/plex command - open folder picker to select Plex media folder."""
        try:
            # This method will trigger a folder picker in the GUI
            # We'll return a special signal that the GUI will intercept
            return ["__FOLDER_PICKER__"]
        except Exception as e:
            logging.error(f"Error in config/plex: {e}")
            return [f"Error: {str(e)}"]
    
    def _save_plex_folder(self, folder_path: str, label: str = "media") -> List[str]:
        """Save Plex folder configuration to database."""
        try:
            if not os.path.exists(folder_path):
                return [f"Error: Folder not found: {folder_path}"]
            
            cursor = self.connection.cursor()
            
            # Count video files
            file_count = self._count_video_files(folder_path)
            
            # Check if this path already exists
            cursor.execute("SELECT folder_label FROM plex_config WHERE folder_path = ?", (folder_path,))
            existing = cursor.fetchone()
            
            if existing:
                return [f"⚠ Folder already configured as '{existing[0]}'", 
                       f"Path: {folder_path}",
                       f"Files: {file_count}"]
            
            # Save configuration
            cursor.execute("""
                INSERT OR REPLACE INTO plex_config (folder_label, folder_path, last_scanned, file_count)
                VALUES (?, ?, datetime('now'), ?)
            """, (label, folder_path, file_count))
            
            self.connection.commit()
            logging.info(f"Saved Plex folder: {folder_path} as '{label}' ({file_count} files)")
            
            return ["✓ Plex Folder Configured",
                   f"Label: {label}",
                   f"Path: {folder_path}",
                   f"Files: {file_count:,} video files detected",
                   "",
                   "Use 'scan/plex' to compare with database"]
        except Exception as e:
            logging.error(f"Error saving Plex folder: {e}")
            return [f"Error: {str(e)}"]
    
    def _get_type_group(self, content_type: str) -> str:
        """
        Map specific content types to their group category.
        
        Movie Group: movie, tv_movie, special, short_film
        Series Group: series, miniseries, short_series
        
        Args:
            content_type: Specific type from database
            
        Returns:
            'movie' or 'series' group classification
        """
        movie_types = {'movie', 'tv_movie', 'special', 'short_film'}
        series_types = {'series', 'miniseries', 'short_series'}
        
        if content_type in movie_types:
            return 'movie'
        elif content_type in series_types:
            return 'series'
        else:
            # Default to movie for unknown types
            return 'movie'
    
    def _handle_scan_plex(self, content_type_filter: Optional[str] = None) -> List[str]:
        """Scan Plex folders and compare with database - show only mismatches."""
        try:
            # Build caches if not already built (once per session)
            # Check GUI's persistent cache flag
            if self.gui and (not hasattr(self.gui, '_caches_built') or not self.gui._caches_built):
                logging.info("Building Plex season cache (first scan this session)...")
                try:
                    self.gui._build_plex_season_cache()
                    
                    # Build TMDB cache if Plex cache exists
                    if hasattr(self.gui, 'plex_season_cache') and self.gui.plex_season_cache:
                        logging.info("Building TMDB season cache...")
                        self.gui._build_tmdb_season_cache()
                        
                        # Compare seasons
                        if hasattr(self.gui, 'tmdb_season_cache') and self.gui.tmdb_season_cache:
                            logging.info("Comparing season availability...")
                            self.gui._compare_season_availability()
                        
                        # Mark caches as built
                        self.gui._caches_built = True
                        logging.info("Caches built and marked as valid for session")
                except Exception as e:
                    logging.error(f"Cache building failed: {e}")
                    # Continue with scan even if cache fails
            
            cursor = self.connection.cursor()
            
            # Check if any folders are configured
            cursor.execute("SELECT folder_label, folder_path FROM plex_config")
            folders = cursor.fetchall()
            
            if not folders:
                return ["No Plex folders configured.",
                       "Use 'config/plex' to set up a folder first."]
            
            results = ["PLEX SCAN REPORT", "=" * 50, ""]
            
            # Scan each configured folder
            all_found_files = []
            for folder_label, folder_path in folders:
                if not os.path.exists(folder_path):
                    results.append(f"⚠ Folder not accessible: {folder_path}")
                    results.append(f"Use 'config/plex' to reconfigure")
                    results.append("")
                    continue
                
                # Scan for video files
                video_files = self._scan_folder_for_videos(folder_path)
                all_found_files.extend(video_files)
                
                # Update last scanned timestamp
                cursor.execute("""
                    UPDATE plex_config 
                    SET last_scanned = datetime('now'), file_count = ?
                    WHERE folder_label = ?
                """, (len(video_files), folder_label))
            
            self.connection.commit()
            
            # Get all content marked as Plex in database (filtered by type if specified)
            if content_type_filter:
                # Map filter to type groups for proper filtering
                if content_type_filter == 'movie':
                    type_filter_clause = "AND c.type IN ('movie', 'tv_movie', 'special', 'short_film')"
                elif content_type_filter == 'series':
                    type_filter_clause = "AND c.type IN ('series', 'miniseries', 'short_series')"
                else:
                    type_filter_clause = ""
            else:
                type_filter_clause = ""
            
            cursor.execute(f"""
                SELECT c.content_id, c.title, c.type, c.year 
                FROM content c
                JOIN user_plex p ON c.content_id = p.content_id
                WHERE 1=1 {type_filter_clause}
                ORDER BY c.title
            """)
            db_plex_items = cursor.fetchall()
            
            # Parse filenames and fuzzy match
            found_titles = []
            for filepath in all_found_files:
                filename = os.path.basename(filepath)
                parsed = self._parse_filename(filename)
                if parsed:
                    found_titles.append(parsed)
            
            # Load ignored titles
            cursor.execute("SELECT title, year FROM plex_ignored")
            ignored_titles = cursor.fetchall()
            ignored_set = set()
            for ignored in ignored_titles:
                key = (ignored['title'].lower(), str(ignored['year']) if ignored['year'] else '')
                ignored_set.add(key)
            
            # Deduplicate found titles (show each series only once)
            unique_found = {}
            for item in found_titles:
                # Check if ignored
                title_key = (item['title'].lower(), str(item.get('year', '')) if item.get('year') else '')
                if title_key in ignored_set:
                    continue
                
                # Apply content type filter if specified (using type groups)
                if content_type_filter:
                    item_type = item.get('type', 'movie')
                    item_group = self._get_type_group(item_type)
                    
                    # Filter by type group, not exact type
                    if content_type_filter != item_group:
                        continue
                
                key = (item['title'], item.get('year', ''), item.get('type', 'movie'))
                if key not in unique_found:
                    unique_found[key] = item
            
            found_titles_unique = list(unique_found.values())
            
            # Create comparison table
            results = ["PLEX SCAN REPORT", "=" * 90, ""]
            results.append(f"Plex Server: {len(found_titles_unique)} unique titles")
            results.append(f"Database: {len(db_plex_items)} marked as Plex")
            results.append("")
            
            # Side-by-side comparison with numbers
            results.append("NO  PLEX SERVER                                    | DATABASE STATUS")
            results.append("-" * 90)
            
            # Track which DB items we've matched
            matched_db_ids = set()
            mismatch_count = 0
            
            # Clear old cache and prepare for new results
            cursor.execute("DELETE FROM plex_scan_cache")
            self.connection.commit()
            
            # First pass: Match all items, check watched status, and prepare for sorting
            items_with_status = []
            for item in found_titles_unique:
                matched_db_item = self._find_best_match(item, db_plex_items)
                
                # Check if watched (only if matched)
                is_watched = False
                if matched_db_item:
                    content_id = matched_db_item['content_id']
                    if matched_db_item['type'] in ['movie', 'tv_movie', 'special', 'short_film']:
                        cursor.execute("SELECT 1 FROM user_watched_movies WHERE content_id = ?", (content_id,))
                        is_watched = cursor.fetchone() is not None
                    else:
                        cursor.execute("SELECT 1 FROM user_watched_series WHERE content_id = ?", (content_id,))
                        is_watched = cursor.fetchone() is not None
                
                items_with_status.append((item, matched_db_item, is_watched))
            
            # Sort: 3-tier system
            # 0 = Unmarked (⚠ NOT MARKED) - needs attention
            # 1 = Marked but unwatched (PLEX ✓) - on server but not watched
            # 2 = Watched (PLEX ✓ w*) - already seen
            # Within each tier, sort alphabetically by title
            def sort_key(item_tuple):
                item, matched, watched = item_tuple
                if not matched:
                    priority = 0  # Unmarked first
                elif not watched:
                    priority = 1  # Marked but unwatched second
                else:
                    priority = 2  # Watched last
                title = item['title'].lower()
                return (priority, title)
            
            sorted_items = sorted(items_with_status, key=sort_key)
            
            # Show Plex server titles with their database status
            for idx, (item, matched_db_item, is_watched) in enumerate(sorted_items, 1):
                type_indicator = "[M]" if "movie" in item.get('type', '').lower() else "[S]"
                year_str = f" ({item['year']})" if item.get('year') else ""
                # Build clean title without season suffix
                # Season info will be shown on separate lines below
                plex_title = f"{type_indicator} {item['title']}{year_str}"
                
                # Save this item to cache table for number-based ignoring
                cursor.execute("""
                    INSERT INTO plex_scan_cache (number, title, year, type)
                    VALUES (?, ?, ?, ?)
                """, (idx, item['title'], item.get('year'), item.get('type')))
                
                # Track matched items
                if matched_db_item:
                    matched_db_ids.add(matched_db_item['content_id'])
                
                # Format display with wider columns
                num_col = f"{idx:2}. "
                # Preserve BLINK markers - don't truncate

                if "BLINK_START:" in plex_title:

                    plex_column = plex_title  # Keep markers intact

                else:

                    plex_column = plex_title[:47].ljust(47)
                if matched_db_item:
                    # Use cached watched status from sort phase
                    watched_indicator = " w*" if is_watched else ""
                    
                    db_year = f" ({matched_db_item['year']})" if ('year' in matched_db_item.keys() and matched_db_item['year']) else ""
                    db_column = f"PLEX ✓ ID: {matched_db_item['content_id']} {matched_db_item['title']}{db_year}{watched_indicator}"
                else:
                    # Show ID and title/year - search entire database with fuzzy matching
                    content_id = "ID: ????????"  # Default if no match
                    
                    # Try multiple search strategies
                    try:
                        # Strategy 1: Exact title + year match
                        cursor.execute("""
                            SELECT content_id, title FROM content 
                            WHERE LOWER(title) = ? AND year = ?
                            LIMIT 1
                        """, (item['title'].lower(), item.get('year')))
                        result = cursor.fetchone()
                        
                        # Strategy 2: Exact title, any year
                        if not result:
                            cursor.execute("""
                                SELECT content_id, title FROM content 
                                WHERE LOWER(title) = ?
                                LIMIT 1
                            """, (item['title'].lower(),))
                            result = cursor.fetchone()
                        
                        # Strategy 3: Fuzzy title match (handles slight variations)
                        if not result:
                            cursor.execute("""
                                SELECT content_id, title FROM content 
                                WHERE LOWER(REPLACE(REPLACE(title, '.', ''), '_', '')) = ?
                                LIMIT 1
                            """, (item['title'].lower().replace('.', '').replace('_', ''),))
                            result = cursor.fetchone()
                        
                        if result:
                            content_id = f"ID: {result[0]}"
                            logging.debug(f"Found ID {result[0]} for '{item['title']}' using database search")
                        else:
                            logging.warning(f"No database match found for '{item['title']}' ({item.get('year', 'no year')})")
                    except Exception as e:
                        logging.error(f"Error looking up content ID: {e}")
                    year_str = f" ({item['year']})" if item.get('year') else ""
                    db_column = f"⚠ x {content_id} {item['title']}{year_str}"
                    mismatch_count += 1
                
                # Main line (title + database status)
                results.append(f"{num_col}{plex_title[:60].ljust(60)} | {db_column}")
                
                # Add season info (series only)
                if "series" in item.get('type', '').lower():
                    series_title = item['title']
                    season_lines = []
                    
                    # Try to get season data from caches
                    plex_cache = self.gui.plex_season_cache if self.gui else {}
                    tmdb_cache = self.gui.tmdb_season_cache if self.gui else {}
                    comp_cache = self.gui.season_comparison_cache if self.gui else {}
                    
                    if series_title in plex_cache:
                        plex_data = plex_cache[series_title]  # {season: [episodes]}
                        tmdb_total = tmdb_cache.get(series_title, 0)
                        
                        # Build server status
                        if isinstance(plex_data, dict) and plex_data:
                            seasons = sorted(plex_data.keys())
                            max_season = max(seasons)
                            
                            # Show what's on server with episode counts
                            server_parts = []
                            for season in seasons:
                                episodes = plex_data[season]
                                ep_count = len(episodes)
                                if ep_count > 0:
                                    server_parts.append(f"S{season}({ep_count}ep)")
                            
                            server_line = "SEASON_SERVER:   Server: " + ", ".join(server_parts)
                            season_lines.append(server_line)
                            
                            # Check for new seasons available
                            if tmdb_total and tmdb_total > max_season:
                                missing = list(range(max_season + 1, tmdb_total + 1))
                                missing_str = "S" + ",".join(map(str, missing))
                                new_line = f"SEASON_NEW:   Available: {missing_str} ⚠ NEW SEASON"
                                season_lines.append(new_line)
                            elif tmdb_total and tmdb_total == max_season:
                                season_lines.append("SEASON_COMPLETE:   Status: All seasons complete ✓")
                        else:
                            # Plex data exists but not in dict format (old cache)
                            season_lines.append("SEASON_UNAVAILABLE:   Server: [Episode data unavailable]")
                    else:
                        # No Plex data for this series
                        season_lines.append("SEASON_UNAVAILABLE:   Server: [Not scanned or no episodes detected]")
                    
                    results.extend(season_lines)
            
            # Commit cache entries
            self.connection.commit()
            
            # Show DB items not found on server (filtered by type if specified)
            results.append("")
            results.append("DATABASE ITEMS NOT ON PLEX SERVER:")
            results.append("-" * 90)
            not_found_count = 0
            watched_but_not_on_plex = []  # Track items marked as watched but not on Plex
            
            for db_item in db_plex_items:
                if db_item['content_id'] not in matched_db_ids:
                    # Apply type filter to "not found" section
                    if content_type_filter:
                        db_item_group = self._get_type_group(db_item['type'])
                        if content_type_filter != db_item_group:
                            continue
                    type_indicator = "[M]" if db_item['type'] in ['movie', 'tv_movie', 'special', 'short_film'] else "[S]"
                    year_str = f" ({db_item['year']})" if ('year' in db_item.keys() and db_item['year']) else ""
                    
                    # Check if this item is in watched list
                    if db_item['type'] in ['movie', 'tv_movie', 'special', 'short_film']:
                        cursor.execute("SELECT 1 FROM user_watched_movies WHERE content_id = ?", (db_item['content_id'],))
                        is_watched = cursor.fetchone() is not None
                    else:
                        cursor.execute("SELECT 1 FROM user_watched_series WHERE content_id = ?", (db_item['content_id'],))
                        is_watched = cursor.fetchone() is not None
                    
                    if is_watched:
                        # FLAG: Marked as watched but not on Plex - data quality issue!
                        results.append(f"{type_indicator} ID: {db_item['content_id']} {db_item['title']}{year_str} ⚠ WATCHED*")
                        watched_but_not_on_plex.append(db_item)
                    else:
                        results.append(f"{type_indicator} ID: {db_item['content_id']} {db_item['title']}{year_str}")
                    not_found_count += 1
            
            if not_found_count == 0:
                results.append("(none)")
            
            # Add warning about watched items not on Plex
            if watched_but_not_on_plex:
                results.append("")
                results.append("⚠ DATA QUALITY WARNING:")
                results.append("-" * 90)
                results.append(f"{len(watched_but_not_on_plex)} item(s) marked as WATCHED but NOT found on Plex server!")
                results.append("These should be on Plex since they were watched from there.")
                results.append("")
                results.append("Possible causes:")
                results.append("  1. Filename doesn't match database title (fuzzy match failed)")
                results.append("  2. File was removed/renamed on Plex server")
                results.append("  3. Wrong content marked as Plex in database")
                results.append("")
                results.append("Recommended actions:")
                for item in watched_but_not_on_plex[:5]:  # Show first 5
                    results.append(f"  • Check: {item['title']} ({item['year']})")
            
            results.append("")
            results.append(f"Summary: {mismatch_count} titles on server not marked | {not_found_count} marked but not on server")
            if watched_but_not_on_plex:
                results.append(f"         {len(watched_but_not_on_plex)} watched items missing from Plex (DATA ISSUE)")
            results.append("")
            results.append("Commands:")
            results.append("  add/id*[ID]/plex               - Mark item as Plex")
            results.append("  ignore/plex/NUMBER             - Ignore numbered item from scan (session-based)")
            results.append("  ignore/plex/t*title/y*year     - Ignore title permanently (saved to database)")
            
            return results
        except Exception as e:
            logging.error(f"Error scanning Plex folders: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_ignore_plex(self, command: str) -> List[str]:
        """
        Handle ignore/plex commands:
        - ignore/plex/NUMBER (session-based, from scan list)
        - ignore/plex/t*title/y*year (permanent, saved to database)
        """
        try:
            # Check if it's a number-based ignore (ignore/plex/22)
            parts = command.split('/')
            if len(parts) == 3 and parts[2].isdigit():
                # Number-based ignore (from database cache)
                item_number = int(parts[2])
                
                # Check if scan cache exists
                cursor = self.connection.cursor()
                cursor.execute("SELECT COUNT(*) FROM plex_scan_cache")
                cache_count = cursor.fetchone()[0]
                
                if cache_count == 0:
                    return ["No recent scan results. Run 'scan/plex' first."]
                
                # Find the item by number in database cache
                cursor.execute("""
                    SELECT title, year FROM plex_scan_cache WHERE number = ?
                """, (item_number,))
                scan_item = cursor.fetchone()
                
                if not scan_item:
                    cursor.execute("SELECT MAX(number) FROM plex_scan_cache")
                    max_num = cursor.fetchone()[0]
                    return [f"Item #{item_number} not found in last scan.",
                           f"Valid range: 1-{max_num}"]
                
                # Add to ignore list using the cached title/year
                title = scan_item['title']
                year = scan_item['year']
                
                # Check if already ignored
                if year:
                    cursor.execute("SELECT * FROM plex_ignored WHERE title = ? AND year = ?", (title, year))
                else:
                    cursor.execute("SELECT * FROM plex_ignored WHERE title = ? AND year IS NULL", (title,))
                
                if cursor.fetchone():
                    year_str = f" ({year})" if year else ""
                    return [f"'{title}{year_str}' is already in the ignore list"]
                
                # Add to ignore list
                cursor.execute("""
                    INSERT INTO plex_ignored (title, year)
                    VALUES (?, ?)
                """, (title, year if year else None))
                
                self.connection.commit()
                
                # Re-run scan to show updated results (ignored item will be missing)
                return self._handle_scan_plex()
            
            # Traditional title-based ignore (ignore/plex/t*title/y*year)
            if '/t*' not in command:
                return ["Invalid format. Use one of:",
                       "  ignore/plex/NUMBER            - Ignore item from last scan",
                       "  ignore/plex/t*title/y*year    - Ignore by title/year"]
            
            title = None
            year = None
            
            for part in parts:
                if part.startswith('t*'):
                    title = part[2:]
                elif part.startswith('y*'):
                    year = part[2:]
            
            if not title:
                return ["Title required. Use: ignore/plex/t*title/y*year"]
            
            cursor = self.connection.cursor()
            
            # Check if already ignored
            if year:
                cursor.execute("SELECT * FROM plex_ignored WHERE title = ? AND year = ?", (title, year))
            else:
                cursor.execute("SELECT * FROM plex_ignored WHERE title = ? AND year IS NULL", (title,))
            
            if cursor.fetchone():
                return [f"'{title}' is already in the ignore list"]
            
            # Add to ignore list
            cursor.execute("""
                INSERT INTO plex_ignored (title, year)
                VALUES (?, ?)
            """, (title, year if year else None))
            
            self.connection.commit()
            
            # Check if there was a recent scan - if so, re-display with update
            cursor.execute("SELECT COUNT(*) FROM plex_scan_cache")
            cache_count = cursor.fetchone()[0]
            
            if cache_count > 0:
                # Re-run scan to show updated results (ignored item will be missing)
                return self._handle_scan_plex()
            else:
                # No recent scan, just return confirmation
                year_str = f" ({year})" if year else ""
                return [f"✓ Added to ignore list: {title}{year_str}",
                       "This title will not show as a warning in future scans"]
        except Exception as e:
            logging.error(f"Error ignoring title: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_unignore_plex(self, command: str) -> List[str]:
        """Handle unignore/plex/t*title/y*year command to remove from ignore list."""
        try:
            # Parse: unignore/plex/t*title/y*year
            if '/t*' not in command:
                return ["Invalid format. Use: unignore/plex/t*title/y*year"]
            
            parts = command.split('/')
            title = None
            year = None
            
            for part in parts:
                if part.startswith('t*'):
                    title = part[2:]
                elif part.startswith('y*'):
                    year = part[2:]
            
            if not title:
                return ["Title required. Use: unignore/plex/t*title/y*year"]
            
            cursor = self.connection.cursor()
            
            # Remove from ignore list
            if year:
                cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year = ?", (title, year))
            else:
                cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year IS NULL", (title,))
            
            if cursor.rowcount == 0:
                return [f"'{title}' was not in the ignore list"]
            
            self.connection.commit()
            
            year_str = f" ({year})" if year else ""
            return [f"✓ Removed from ignore list: {title}{year_str}"]
        except Exception as e:
            logging.error(f"Error unignoring title: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_view_plex_ignore(self) -> List[str]:
        """View all items in the Plex ignore list with numbers for easy deletion."""
        try:
            cursor = self.connection.cursor()
            cursor.execute("""
                SELECT title, year 
                FROM plex_ignored 
                ORDER BY title
            """)
            ignored_items = cursor.fetchall()
            
            if not ignored_items:
                return ["No items in the Plex ignore list."]
            
            results = ["PLEX IGNORE LIST", "=" * 70, ""]
            results.append(f"Total ignored: {len(ignored_items)}")
            results.append("")
            results.append("NO  TITLE (YEAR)")
            results.append("-" * 70)
            
            # Clear old cache and save new entries
            cursor.execute("DELETE FROM plex_ignore_cache")
            
            for idx, item in enumerate(ignored_items, 1):
                year_str = f" ({item['year']})" if item['year'] else " (no year)"
                results.append(f"{idx:2}. {item['title']}{year_str}")
                
                # Cache for number-based deletion
                cursor.execute("""
                    INSERT INTO plex_ignore_cache (number, title, year)
                    VALUES (?, ?, ?)
                """, (idx, item['title'], item['year']))
            
            # Commit cache entries
            self.connection.commit()
            
            results.append("")
            results.append("Commands:")
            results.append("  del/plex/ignore/NUMBER         - Remove item by number")
            results.append("  del/plex/ignore/t*title/y*year - Remove item by title/year")
            
            return results
        except Exception as e:
            logging.error(f"Error viewing ignore list: {e}")
            return [f"Error: {str(e)}"]
    
    def _handle_delete_plex_ignore(self, command: str) -> List[str]:
        """
        Handle del/plex/ignore commands:
        - del/plex/ignore/NUMBER (from numbered list)
        - del/plex/ignore/t*title/y*year (by title/year)
        """
        try:
            # Parse command after 'del/plex/ignore/'
            remainder = command[16:]  # Skip 'del/plex/ignore/' (16 chars)
            
            # Check if it's a number-based delete
            if remainder.isdigit():
                item_number = int(remainder)
                
                # Check if ignore cache exists
                cursor = self.connection.cursor()
                cursor.execute("SELECT COUNT(*) FROM plex_ignore_cache")
                cache_count = cursor.fetchone()[0]
                
                if cache_count == 0:
                    return ["No recent ignore list. Run 'print/plex/ignore' first."]
                
                # Find the item by number in database cache
                cursor.execute("""
                    SELECT title, year FROM plex_ignore_cache WHERE number = ?
                """, (item_number,))
                ignore_item = cursor.fetchone()
                
                if not ignore_item:
                    cursor.execute("SELECT MAX(number) FROM plex_ignore_cache")
                    max_num = cursor.fetchone()[0]
                    return [f"Item #{item_number} not found in ignore list.",
                           f"Valid range: 1-{max_num}"]
                
                # Delete from database
                title = ignore_item['title']
                year = ignore_item['year']
                
                if year:
                    cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year = ?", (title, year))
                else:
                    cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year IS NULL", (title,))
                
                if cursor.rowcount == 0:
                    return [f"Failed to remove item #{item_number}"]
                
                self.connection.commit()
                
                # Re-display ignore list to show item removed
                return self._handle_view_plex_ignore()
            
            # Traditional title-based delete (del/plex/ignore/t*title/y*year)
            if '/t*' not in command:
                return ["Invalid format. Use one of:",
                       "  del/plex/ignore/NUMBER         - Remove by number from list",
                       "  del/plex/ignore/t*title/y*year - Remove by title/year"]
            
            parts = command.split('/')
            title = None
            year = None
            
            for part in parts:
                if part.startswith('t*'):
                    title = part[2:]
                elif part.startswith('y*'):
                    year = part[2:]
            
            if not title:
                return ["Title required. Use: del/plex/ignore/t*title/y*year"]
            
            cursor = self.connection.cursor()
            
            # Remove from ignore list
            if year:
                cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year = ?", (title, year))
            else:
                cursor.execute("DELETE FROM plex_ignored WHERE title = ? AND year IS NULL", (title,))
            
            if cursor.rowcount == 0:
                return [f"'{title}' was not in the ignore list"]
            
            self.connection.commit()
            
            # Check if there was a recent ignore list view - if so, re-display
            cursor.execute("SELECT COUNT(*) FROM plex_ignore_cache")
            cache_count = cursor.fetchone()[0]
            
            if cache_count > 0:
                # Re-display ignore list to show item removed
                return self._handle_view_plex_ignore()
            else:
                # No recent list view, just return confirmation
                year_str = f" ({year})" if year else ""
                return [f"✓ Removed from ignore list: {title}{year_str}",
                       "This title will now show warnings in future scans"]
        except Exception as e:
            logging.error(f"Error deleting from ignore list: {e}")
            return [f"Error: {str(e)}"]
    
    def _count_video_files(self, folder_path: str) -> int:
        """Count video files in folder. Only counts in specified folder and direct subfolders."""
        video_extensions = {'.mkv', '.mp4', '.avi', '.m4v', '.mov', '.wmv', '.flv', '.webm', '.mpg', '.mpeg'}
        count = 0
        try:
            for root, dirs, files in os.walk(folder_path):
                # Filter out hidden and system directories
                dirs[:] = [d for d in dirs if not d.startswith('.') and not d.startswith('$') 
                          and d.lower() not in ['system volume information', '$recycle.bin', 'recycler']]
                
                # Limit depth: only go 2 levels deep
                depth = root[len(folder_path):].count(os.sep)
                if depth > 1:
                    dirs[:] = []
                
                for file in files:
                    # Skip hidden and system files
                    if file.startswith('.') or file.startswith('$'):
                        continue
                    
                    if os.path.splitext(file.lower())[1] in video_extensions:
                        count += 1
        except Exception as e:
            logging.error(f"Error counting files: {e}")
        return count
    
    def _scan_folder_for_videos(self, folder_path: str) -> List[str]:
        """Scan folder for video files and return file paths. Only scans specified folder and direct subfolders."""
        video_extensions = {'.mkv', '.mp4', '.avi', '.m4v', '.mov', '.wmv', '.flv', '.webm', '.mpg', '.mpeg'}
        video_files = []
        try:
            # Walk through folder with depth limit
            for root, dirs, files in os.walk(folder_path):
                # Filter out hidden and system directories
                dirs[:] = [d for d in dirs if not d.startswith('.') and not d.startswith('$') 
                          and d.lower() not in ['system volume information', '$recycle.bin', 'recycler']]
                
                # Limit depth: only go 2 levels deep (main folder + 1 subfolder level)
                depth = root[len(folder_path):].count(os.sep)
                if depth > 1:
                    dirs[:] = []  # Don't go deeper
                
                for file in files:
                    # Skip hidden and system files
                    if file.startswith('.') or file.startswith('$'):
                        continue
                    
                    # Skip files in recycle bin or system folders
                    if '$RECYCLE.BIN' in root or 'System Volume Information' in root:
                        continue
                    
                    if os.path.splitext(file.lower())[1] in video_extensions:
                        video_files.append(os.path.join(root, file))
        except Exception as e:
            logging.error(f"Error scanning folder: {e}")
        return video_files
    
    def _parse_filename(self, filename: str) -> Dict[str, Any]:
        """Parse title and year from filename."""
        try:
            # Remove extension
            name = os.path.splitext(filename)[0]
            
            # Try to find year in parentheses: (2020)
            year_match = re.search(r'\((\d{4})\)', name)
            if year_match:
                year = year_match.group(1)
                title = name[:year_match.start()].strip()
            else:
                # Try to find standalone year: 2020
                year_match = re.search(r'\b(19\d{2}|20\d{2})\b', name)
                if year_match:
                    year = year_match.group(1)
                    title = name[:year_match.start()].strip()
                else:
                    title = name
                    year = None
            
            # Clean up title - replace dots, underscores with spaces
            title = title.replace('.', ' ').replace('_', ' ')
            
            # Try to detect if it's a series (has season/episode indicators)
            is_series = bool(re.search(r'[Ss]\d{1,2}[Ee]\d{1,2}|Season\s+\d+|S\d{1,2}E\d{1,2}', name, re.IGNORECASE))
            
            # For series, remove season/episode info from title
            if is_series:
                # Remove patterns like "S01E01", "s01e01", "Season 1", etc.
                title = re.sub(r'\s*[Ss]\d{1,2}[Ee]\d{1,2}.*$', '', title, flags=re.IGNORECASE)
                title = re.sub(r'\s*Season\s+\d+.*$', '', title, flags=re.IGNORECASE)
                title = title.strip()
            
            # Remove quality indicators
            title = re.sub(r'\b(1080p|720p|2160p|4K|BluRay|WEB-DL|HDTV|x264|x265|HEVC).*$', '', title, flags=re.IGNORECASE)
            title = title.strip()
            
            return {
                'title': title,
                'year': year,
                'type': 'series' if is_series else 'movie',
                'original_filename': filename
            }
        except Exception as e:
            logging.error(f"Error parsing filename {filename}: {e}")
            return None
    
    def _fuzzy_match(self, file_info: Dict, db_item: Any) -> bool:
        """
        Smart fuzzy match file info with database item.
        
        Prioritizes exact matches over substring matches.
        For substring matches without exact match, requires year validation to avoid false positives.
        """
        try:
            # Normalize titles for comparison
            file_title = file_info['title'].lower().strip()
            db_title = db_item['title'].lower().strip()
            
            # Get year from db_item (sqlite3.Row object)
            db_year = db_item['year'] if 'year' in db_item.keys() else None
            file_year = file_info.get('year')
            
            # Direct match - highest priority
            if file_title == db_title:
                # Check year if available
                if file_year and db_year:
                    return str(file_year) == str(db_year)
                return True
            
            # Remove common articles and punctuation for comparison
            def clean_title(title):
                # Convert & to and
                title = title.replace('&', 'and')
                # Remove leading articles
                title = re.sub(r'^(the|a|an)\s+', '', title, flags=re.IGNORECASE)
                
                # Normalize sequel numbers (handle "3" vs "the Third", "4" vs "Forever After", etc.)
                # Map common sequel patterns
                sequel_map = {
                    r'\b3\b': 'the third',
                    r'\b4\b': 'the fourth',
                    r'\b2\b': 'the second',
                    r'\b5\b': 'the fifth',
                    r'\biii\b': 'the third',
                    r'\biv\b': 'the fourth',
                    r'\bii\b': 'the second',
                    r'\bv\b': 'the fifth',
                }
                for pattern, replacement in sequel_map.items():
                    title = re.sub(pattern, replacement, title, flags=re.IGNORECASE)
                
                # Remove all punctuation and special characters
                title = re.sub(r'[^\w\s]', '', title)
                # Normalize multiple spaces to single space
                title = re.sub(r'\s+', ' ', title)
                return title.strip()
            
            clean_file = clean_title(file_title)
            clean_db = clean_title(db_title)
            
            # Exact match after cleaning - second priority
            if clean_file == clean_db:
                if file_year and db_year:
                    return str(file_year) == str(db_year)
                return True
            
            # Substring match - REQUIRES year validation when no exact match
            # This prevents "Shrek" matching "Shrek the Third" without year confirmation
            if clean_file in clean_db or clean_db in clean_file:
                # CRITICAL: For substring matches, REQUIRE year match if file has year
                # This prevents false positives in franchise titles
                if file_year and db_year:
                    return str(file_year) == str(db_year)
                elif file_year and not db_year:
                    # File has year but DB doesn't - can't validate, reject to be safe
                    return False
                elif not file_year and db_year:
                    # File has no year but DB does - only allow if substring match is strong
                    # Strong = one is significantly longer (likely extended edition/remaster)
                    # Weak = similar lengths (likely different movies in franchise)
                    len_diff = abs(len(clean_file) - len(clean_db))
                    # If length difference is small, it's likely a franchise issue (e.g., "Shrek" vs "Shrek the Third")
                    # Require at least 10 characters difference for extended editions
                    if len_diff < 10:
                        return False  # Too risky - likely different movies in same franchise
                    return True
                else:
                    # Neither has year - allow only if very close match
                    len_diff = abs(len(clean_file) - len(clean_db))
                    if len_diff < 10:
                        return False  # Too risky without year validation
                    return True
            
            return False
        except Exception as e:
            logging.error(f"Error in fuzzy match: {e}")
            return False
    
    def _find_best_match(self, file_info: Dict, db_items: List[Any]) -> Optional[Any]:
        """
        Find the best matching database item for a file.
        
        Prioritizes:
        1. Exact title match with year
        2. Exact title match without year
        3. Longest title match (more specific)
        4. Shortest title match (less specific)
        
        Returns the best matching database item or None.
        """
        try:
            matches = []
            
            for db_item in db_items:
                if self._fuzzy_match(file_info, db_item):
                    # Calculate match score
                    file_title = file_info['title'].lower().strip()
                    db_title = db_item['title'].lower().strip()
                    file_year = file_info.get('year')
                    db_year = db_item['year'] if 'year' in db_item.keys() else None
                    
                    # Score factors:
                    exact_match = 1000 if file_title == db_title else 0
                    year_match = 500 if (file_year and db_year and str(file_year) == str(db_year)) else 0
                    title_length = len(db_title)  # Prefer longer (more specific) titles
                    
                    score = exact_match + year_match + title_length
                    matches.append((score, db_item))
            
            if not matches:
                return None
            
            # Return highest scoring match
            matches.sort(key=lambda x: x[0], reverse=True)
            return matches[0][1]
            
        except Exception as e:
            logging.error(f"Error finding best match: {e}")
            return None
    
    def _handle_add_note(self, command: str) -> List[str]:
        """Handle add note command: add/note/t*title/y*year/type/* note text"""
        try:
            # Parse: add/note/filters/* note text
            if '/*' not in command:
                return ["Invalid note format. Use: add/note/t*title/y*year/type/* note text"]
            
            filter_part, note_text = command.split('/*', 1)
            filter_part = filter_part[9:]  # Remove 'add/note/'
            
            if not note_text.strip():
                return ["Note text cannot be empty"]
            
            # Extract selection number if present (FIXED)
            selection_number = None
            parts = filter_part.split('/')
            if parts[-1].isdigit():
                selection_number = int(parts[-1])
                filter_part = '/'.join(parts[:-1])  # Remove number from filters
            
            # Parse filters
            filters = self._parse_filters(filter_part)
            
            # Check if using ID filter (direct access) - do this FIRST
            has_id = any(f['type'] == 'id' for f in filters)
            
            # Validate required filters ONLY if not using ID
            if not has_id:
                has_title = any(f['type'] == 't' for f in filters)
                has_year = any(f['type'] in ['y', 'ya'] for f in filters) 
                has_type = any(f['type'] == 'type' for f in filters)
                
                if not (has_title and has_year and has_type):
                    return ["Add note requires title (t*), year (y* or ya*), and type (movies/series), OR use id*"]
            
            # Check if using ID filter (direct access)
            has_id = any(f['type'] == 'id' for f in filters)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                if has_id:
                    return ["No content found with that ID"]
                return ["No content found matching your criteria"]
            elif len(matching_content) > 1 and not has_id:
                # Handle numbered selection (FIXED)
                if selection_number and 1 <= selection_number <= len(matching_content):
                    content = matching_content[selection_number - 1]
                else:
                    # Multiple matches - show options
                    output = [
                        f"Multiple matches found ({len(matching_content)} items):",
                        "",
                        "Content options:"
                    ]
                    for i, content in enumerate(matching_content[:10], 1):
                        title_info = self._format_content_summary(content)
                        output.append(f"{i:2}. {title_info}")
                    
                    if len(matching_content) > 10:
                        output.append(f"    ... and {len(matching_content) - 10} more")
                    
                    output.extend([
                        "",
                        "Use more specific filters to narrow down to one item,",
                        "or add a number: add/note/t*title/y*year/type/1/* note text"
                    ])
                    return output
            else:
                # Single match - use it
                content = matching_content[0]
            
            # Add note to selected content
            cursor = self.connection.cursor()
            
            cursor.execute('''
                INSERT INTO user_notes (content_id, note_text, date_added)
                VALUES (?, ?, CURRENT_TIMESTAMP)
            ''', (content['content_id'], note_text.strip()))
            
            self.connection.commit()
            
            # Return updated content display instead of confirmation message
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error adding note: {e}")
            return [f"Error adding note: {str(e)}"]

    def _handle_view_note(self, command: str) -> List[str]:
        """Handle view note command: view/note/t*title/y*year/type"""
        try:
            filter_part = command[10:]  # Remove 'view/note/'
            filters = self._parse_filters(filter_part)
            
            # Check if using ID filter (direct access)
            has_id = any(f['type'] == 'id' for f in filters)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) == 0:
                if has_id:
                    return ["No content found with that ID"]
                return ["No content found matching your criteria"]
            elif len(matching_content) > 1 and not has_id:
                return ["Multiple matches found. Use more specific filters to identify one item."]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            # Get all notes for this content
            cursor.execute('''
                SELECT note_id, note_text, date_added 
                FROM user_notes 
                WHERE content_id = ? 
                ORDER BY date_added ASC
            ''', (content['content_id'],))
            
            notes = cursor.fetchall()
            
            if not notes:
                return [f"No notes found for {content['title']} ({content['year']})"]
            
            output = [
                f"Notes for {content['title']} ({content['year']}):",
                ""
            ]
            
            for i, note in enumerate(notes, 1):
                date_part = note[2][:10] if note[2] else "Unknown date"
                output.append(f"{i:2}. [{date_part}] {note[1]}")
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing notes: {e}")
            return [f"Error viewing notes: {str(e)}"]

    def _handle_edit_note(self, command: str) -> List[str]:
        """Handle edit note command: edit/note/t*title/y*year/type/number/* new text"""
        try:
            if '/*' not in command:
                return ["Invalid edit format. Use: edit/note/t*title/y*year/type/number/* new text"]
            
            filter_part, new_text = command.split('/*', 1)
            filter_part = filter_part[10:]  # Remove 'edit/note/'
            
            # Extract note number from end of filters
            parts = filter_part.split('/')
            if not parts[-1].isdigit():
                return ["Specify note number to edit: edit/note/filters/1/* new text"]
            
            note_number = int(parts[-1])
            filter_part = '/'.join(parts[:-1])
            
            filters = self._parse_filters(filter_part)
            
            # Check if using ID filter (direct access)
            has_id = any(f['type'] == 'id' for f in filters)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) != 1:
                if has_id:
                    return ["No content found with that ID"]
                return ["Must specify exactly one content item to edit notes"]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            # Get notes for this content
            cursor.execute('''
                SELECT note_id, note_text 
                FROM user_notes 
                WHERE content_id = ? 
                ORDER BY date_added ASC
            ''', (content['content_id'],))
            
            notes = cursor.fetchall()
            
            if not notes:
                return [f"No notes found for {content['title']} ({content['year']})"]
            
            if note_number < 1 or note_number > len(notes):
                return [f"Note number {note_number} not found. Available: 1-{len(notes)}"]
            
            # Update the specified note
            note_to_edit = notes[note_number - 1]
            cursor.execute('''
                UPDATE user_notes 
                SET note_text = ?, date_added = CURRENT_TIMESTAMP
                WHERE note_id = ?
            ''', (new_text.strip(), note_to_edit[0]))
            
            self.connection.commit()
            
            # Return updated content display instead of confirmation message
            return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error editing note: {e}")
            return [f"Error editing note: {str(e)}"]

    def _handle_delete_note(self, command: str) -> List[str]:
        """Handle delete note command: delete/note/t*title/y*year/type/number or /all"""
        try:
            filter_part = command[12:]  # Remove 'delete/note/'
            
            # Check for /all at the end
            if filter_part.endswith('/all'):
                delete_all = True
                filter_part = filter_part[:-4]
                note_number = None
            else:
                delete_all = False
                parts = filter_part.split('/')
                if parts[-1].isdigit():
                    note_number = int(parts[-1])
                    filter_part = '/'.join(parts[:-1])
                else:
                    return ["Specify note number or 'all': delete/note/filters/1 or delete/note/filters/all"]
            
            filters = self._parse_filters(filter_part)
            
            # Check if using ID filter (direct access)
            has_id = any(f['type'] == 'id' for f in filters)
            
            # CRITICAL FIX: Use robust search instead of basic content finder
            matching_content = self._search_database(filters)
            
            if len(matching_content) != 1:
                if has_id:
                    return ["No content found with that ID"]
                return ["Must specify exactly one content item to delete notes"]
            
            content = matching_content[0]
            cursor = self.connection.cursor()
            
            if delete_all:
                # Delete all notes for this content
                cursor.execute('SELECT COUNT(*) FROM user_notes WHERE content_id = ?', (content['content_id'],))
                note_count = cursor.fetchone()[0]
                
                if note_count == 0:
                    return [f"No notes found for {content['title']} ({content['year']})"]
                
                cursor.execute('DELETE FROM user_notes WHERE content_id = ?', (content['content_id'],))
                self.connection.commit()
                
                # Return updated content display instead of confirmation message
                return self._refresh_content_display(content, filters)
            
            else:
                # Delete specific note
                cursor.execute('''
                    SELECT note_id, note_text 
                    FROM user_notes 
                    WHERE content_id = ? 
                    ORDER BY date_added ASC
                ''', (content['content_id'],))
                
                notes = cursor.fetchall()
                
                if not notes:
                    return [f"No notes found for {content['title']} ({content['year']})"]
                
                if note_number < 1 or note_number > len(notes):
                    return [f"Note number {note_number} not found. Available: 1-{len(notes)}"]
                
                note_to_delete = notes[note_number - 1]
                cursor.execute('DELETE FROM user_notes WHERE note_id = ?', (note_to_delete[0],))
                self.connection.commit()
                
                # Return updated content display instead of confirmation message
                return self._refresh_content_display(content, filters)
            
        except Exception as e:
            logging.error(f"Error deleting note: {e}")
            return [f"Error deleting note: {str(e)}"]

    def _format_content_summary(self, content: sqlite3.Row) -> str:
        """Format a brief content summary for selection lists."""
        type_indicator = "[M]" if content['type'] == 'movie' else "[S]"
        rating_str = f"{content['rating']}/10" if content['rating'] else "N/A"
        
        if content['type'] == 'series':
            year_str = str(content['year']) if content['year'] else "Unknown"
            if content['end_year'] and content['end_year'] != content['year']:
                year_str += f"-{content['end_year']}"
            seasons = f" | {content['num_seasons']} seasons" if content['num_seasons'] else ""
            return f"{type_indicator} {content['title']} ({year_str}){seasons} | {rating_str}"
        else:
            return f"{type_indicator} {content['title']} ({content['year']}) | {rating_str}"

    def _get_content_notes(self, content_id: str) -> List[sqlite3.Row]:
        """Get all notes for a specific content item."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('''
                SELECT note_id, note_text, date_added 
                FROM user_notes 
                WHERE content_id = ? 
                ORDER BY date_added ASC
            ''', (content_id,))
            return cursor.fetchall()
        except Exception:
            return []

    def _get_content_notes_count(self, content_id: str) -> int:
        """Get the number of notes for a specific content item."""
        try:
            cursor = self.connection.cursor()
            cursor.execute('SELECT COUNT(*) FROM user_notes WHERE content_id = ?', (content_id,))
            return cursor.fetchone()[0]
        except Exception:
            return 0



    # ========================================================================
    # MAINTENANCE NOTES HANDLERS
    # ========================================================================
    


    def _handle_view_maintenance_notes(self, command: str) -> List[str]:
        """
        Handle viewing maintenance notes with priority filtering.
        
        NOTE: Pagination is handled in the GUI display layer, not here.
              This method just returns formatted lines.
        
        Commands:
            print/notes/maint                 - View all notes
            print/notes/maint/priority*N      - Filter by priority
        
        Priority System:
            0 = COMPLETED
            1 = IN PROGRESS  
            2 = TESTING
            3-9 = IDLE (prioritized queue)
        
        Returns:
            List[str]: Formatted notes display (pagination handled by GUI)
        """
        try:
            cursor = self.connection.cursor()
            
            # Parse priority filter if present
            priority_filter = None
            if 'priority*' in command:
                try:
                    priority_str = command.split('priority*')[1].split('/')[0]
                    priority_filter = int(priority_str)
                    if not (0 <= priority_filter <= 9):
                        return ["Priority must be between 0-9"]
                except (ValueError, IndexError):
                    return ["Invalid priority format. Use: priority*N where N is 0-9"]
            
            # Build query - priority 0 (COMPLETED) goes to bottom
            if priority_filter is not None:
                cursor.execute("""
SELECT note_id, note_text, date_created, date_modified, priority, title
FROM maintenance_notes
WHERE priority = ?
ORDER BY CASE WHEN priority = 0 THEN 1 ELSE 0 END, priority ASC, date_modified DESC
""", (priority_filter,))
            else:
                cursor.execute("""
SELECT note_id, note_text, date_created, date_modified, priority, title
FROM maintenance_notes
ORDER BY CASE WHEN priority = 0 THEN 1 ELSE 0 END, priority ASC, date_modified DESC
""")
            
            notes = cursor.fetchall()
            
            if not notes:
                if priority_filter is not None:
                    return [f"No maintenance notes found with priority {priority_filter}"]
                return ["No maintenance notes found"]
            
            # Format output - simple, no pagination logic
            output = ["MAINTENANCE NOTES", "=" * 80, ""]
            
            if priority_filter is not None:
                output[0] += f" (Priority {priority_filter})"
            
            # Priority labels
            priority_labels = {
                0: "COMPLETED",
                1: "IN PROGRESS",
                2: "TESTING",
                3: "IDLE - High Priority",
                4: "IDLE - High Priority",
                5: "IDLE - Medium Priority",
                6: "IDLE - Medium Priority",
                7: "IDLE - Low Priority",
                8: "IDLE - Low Priority",
                9: "IDLE - Lowest Priority"
            }
            
            current_priority = None
            first_note_in_section = True
            
            for note in notes:
                note_id, note_text, date_created, date_modified, priority, title = note
                
                # Add priority section header if needed
                if priority != current_priority:
                    if current_priority is not None:
                        output.append("")
                    current_priority = priority
                    first_note_in_section = True
                    output.append(f"Priority {priority}: {priority_labels.get(priority, 'IDLE')}")
                    output.append("-" * 80)
                
                # Format dates
                modified = date_modified if date_modified else date_created
                modified_str = modified.split('.')[0] if modified else "Unknown"
                
                # Format note (handle multi-line notes)
                note_lines = note_text.strip().split('\\n')
                
                # Add separator between notes (not before first)
                if not first_note_in_section:
                    output.append("─" * 80)
                
                first_note_in_section = False
                
                # Add note marker for pagination detection
                output.append("MAINT_NOTE_START")
                
                # Format with markers for display formatter
                title_marker = f"MAINT_TITLE_COMPLETE:{title}" if priority == 0 else f"MAINT_TITLE:{title}"
                output.append(f"{title_marker}|ID:{note_id}|MODIFIED:{modified_str}")
                
                if len(note_lines) == 1:
                    output.append(f"  Note: {note_lines[0]}")
                else:
                    output.append(f"  Note:")
                    for i, line in enumerate(note_lines, 1):
                        output.append(f"    {i}. {line}")
                
                # End marker for pagination detection
                output.append("MAINT_NOTE_END")
            
            output.append("=" * 80)
            output.append(f"Total: {len(notes)} notes")
            
            return output
            
        except Exception as e:
            logging.error(f"Error viewing maintenance notes: {e}")
            return [f"Error viewing maintenance notes: {str(e)}"]

    def _handle_add_maintenance_note(self, command: str) -> List[str]:
        """
        Handle adding a new maintenance note.
        
        Command format:
            add/note/maint/title*[title text]/*[note text][/priority*N]
            
        Title is REQUIRED. Priority defaults to 5 if not specified.
        
        Args:
            command: Full command string
            
        Returns:
            List[str]: Confirmation message with updated notes display
        """
        try:
            # Parse: add/note/maint/title*[title]/*[note text][/priority*N]
            if '/*' not in command:
                return ["Invalid format. Use: add/note/maint/title*[title]/*[note text]"]
            
            if '/title*' not in command:
                return ["Title is required. Use: add/note/maint/title*[title]/*[note text]"]
            
            filter_part, note_text = command.split('/*', 1)
            note_text = note_text.strip()
            
            if not note_text:
                return ["Note text cannot be empty"]
            
            # Extract title (REQUIRED)
            if 'title*' not in filter_part:
                return ["Title is required. Use: add/note/maint/title*[title]/*[note text]"]
            
            try:
                title_part = filter_part.split('title*')[1]
                # Title is everything after title* until next / or end
                if '/' in title_part:
                    title = title_part.split('/')[0].strip()
                else:
                    title = title_part.strip()
                
                if not title:
                    return ["Title cannot be empty"]
            except (IndexError, ValueError):
                return ["Invalid title format. Use: title*[your title text]"]
            
            # Extract priority (default to 5 if not specified)
            priority = 5
            if 'priority*' in filter_part:
                try:
                    priority_str = filter_part.split('priority*')[1].split('/')[0]
                    priority = int(priority_str)
                    if not (0 <= priority <= 9):
                        return ["Priority must be between 0-9"]
                except (ValueError, IndexError):
                    return ["Invalid priority format"]
            
            # Insert note with title
            cursor = self.connection.cursor()
            cursor.execute("""
INSERT INTO maintenance_notes (note_text, priority, title, date_created, date_modified)
VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
""", (note_text, priority, title))
            
            self.connection.commit()
            note_id = cursor.lastrowid
            
            logging.info(f"Added maintenance note ID {note_id} with title '{title}' and priority {priority}")
            
            # Return updated notes display (preserves page context in GUI)
            return self._handle_view_maintenance_notes('print/notes/maint')
            
        except Exception as e:
            logging.error(f"Error adding maintenance note: {e}")
            return [f"Error adding maintenance note: {str(e)}"]
    
    def _handle_edit_maintenance_note(self, command: str) -> List[str]:
        """
        Handle editing an existing maintenance note.
        
        Command formats:
            edit/note/maint/id*N/line/N/* new text    - Edit specific line
            edit/note/maint/id*N/append/* new text    - Append to note
            edit/note/maint/id*N/replace/* new text   - Replace entire note
            edit/note/maint/id*N/priority*N          - Change priority
            edit/note/maint/id*N/priority*N          - Change priority
        
        Args:
            command: Full command string
            
        Returns:
            List[str]: Confirmation message with updated notes display
        """
        try:
            # Check if this is a priority or title change (doesn't need text)
            if ('priority*' in command or 'title*' in command) and '/*' not in command:
                filter_part = command
                new_text = None
            else:
                # Parse command for text-based edits
                if '/*' not in command:
                    return ["Invalid format. Use: edit/note/maint/id*N/mode/* text OR edit/note/maint/id*N/priority*N"]
                
                filter_part, new_text = command.split('/*', 1)
                new_text = new_text.strip()
                
                if not new_text:
                    return ["New text cannot be empty"]
            
            # Extract note ID
            if 'id*' not in filter_part:
                return ["Note ID required. Use: edit/note/maint/id*N/mode/* text"]
            
            try:
                note_id = int(filter_part.split('id*')[1].split('/')[0])
            except (ValueError, IndexError):
                return ["Invalid note ID format"]
            
            # Get existing note
            cursor = self.connection.cursor()
            cursor.execute("SELECT note_text FROM maintenance_notes WHERE note_id = ?", (note_id,))
            result = cursor.fetchone()
            
            if not result:
                return [f"Note ID {note_id} not found"]
            
            existing_text = result[0]
            
            # Check for title change first
            if 'title*' in filter_part:
                # Change title
                try:
                    title_part = filter_part.split('title*')[1]
                    if '/' in title_part:
                        new_title = title_part.split('/')[0].strip()
                    else:
                        new_title = title_part.strip()
                    
                    if not new_title:
                        return ["Title cannot be empty"]
                except (ValueError, IndexError):
                    return ["Invalid title format"]
                
                # Update title only
                cursor.execute("""
UPDATE maintenance_notes 
SET title = ?, date_modified = CURRENT_TIMESTAMP
WHERE note_id = ?
""", (new_title, note_id))
                
                self.connection.commit()
                
                logging.info(f"Updated maintenance note ID {note_id} title to '{new_title}'")
                
                # Return updated notes display
                return self._handle_view_maintenance_notes('print/notes/maint')
            
            # Check for priority change
            elif 'priority*' in filter_part:
                # Change priority
                try:
                    new_priority = int(filter_part.split('priority*')[1].split('/')[0])
                    if not (0 <= new_priority <= 9):
                        return ["Priority must be between 0-9"]
                except (ValueError, IndexError):
                    return ["Invalid priority format"]
                
                # Update priority only
                cursor.execute("""
UPDATE maintenance_notes 
SET priority = ?, date_modified = CURRENT_TIMESTAMP
WHERE note_id = ?
""", (new_priority, note_id))
                
                self.connection.commit()
                
                logging.info(f"Updated maintenance note ID {note_id} priority to {new_priority}")
                
                # Return updated notes display
                return self._handle_view_maintenance_notes('print/notes/maint')
            
                        # Determine edit mode
            if '/line/' in filter_part:
                # Edit specific line
                try:
                    line_num = int(filter_part.split('/line/')[1].split('/')[0])
                except (ValueError, IndexError):
                    return ["Invalid line number format"]
                
                lines = existing_text.split('\\n')
                if line_num < 1 or line_num > len(lines):
                    return [f"Line {line_num} not found. Available lines: 1-{len(lines)}"]
                
                lines[line_num - 1] = new_text
                updated_text = '\\n'.join(lines)
                
            elif '/append' in filter_part:
                # Append to note
                updated_text = existing_text + '\\n' + new_text
                
            elif '/replace' in filter_part:
                # Replace entire note
                updated_text = new_text
                
            else:
                return ["Edit mode required: /line/N, /append, or /replace"]
            
            # Update note
            cursor.execute("""
UPDATE maintenance_notes 
SET note_text = ?, date_modified = CURRENT_TIMESTAMP
WHERE note_id = ?
""", (updated_text, note_id))
            
            self.connection.commit()
            
            logging.info(f"Updated maintenance note ID {note_id}")
            
            # Return updated notes display (preserves page context in GUI)
            return self._handle_view_maintenance_notes('print/notes/maint')
            
        except Exception as e:
            logging.error(f"Error editing maintenance note: {e}")
            return [f"Error editing maintenance note: {str(e)}"]
    
    def _handle_delete_maintenance_note(self, command: str) -> List[str]:
        """
        Handle deleting a maintenance note.
        
        Command format:
            del/note/maint/id*N
        
        Args:
            command: Full command string
            
        Returns:
            List[str]: Confirmation message with updated notes display
        """
        try:
            # Parse: del/note/maint/id*N
            if 'id*' not in command:
                return ["Note ID required. Use: del/note/maint/id*N"]
            
            try:
                note_id = int(command.split('id*')[1].split('/')[0])
            except (ValueError, IndexError):
                return ["Invalid note ID format"]
            
            # Check if note exists
            cursor = self.connection.cursor()
            cursor.execute("SELECT note_text FROM maintenance_notes WHERE note_id = ?", (note_id,))
            result = cursor.fetchone()
            
            if not result:
                return [f"Note ID {note_id} not found"]
            
            # Delete note
            cursor.execute("DELETE FROM maintenance_notes WHERE note_id = ?", (note_id,))
            self.connection.commit()
            
            logging.info(f"Deleted maintenance note ID {note_id}")
            
            # Return updated notes display (preserves page context in GUI)
            return self._handle_view_maintenance_notes('print/notes/maint')
            
        except Exception as e:
            logging.error(f"Error deleting maintenance note: {e}")
            return [f"Error deleting maintenance note: {str(e)}"]
    
    def _handle_export_maintenance_notes(self, command: str) -> List[str]:
        """
        Handle exporting maintenance notes to a text file.
        
        Command format:
            export/notes/maint
        
        Returns:
            List[str]: Export confirmation message
        """
        try:
            cursor = self.connection.cursor()
            
            # Get all notes
            cursor.execute("""
SELECT note_id, note_text, date_created, date_modified, priority
FROM maintenance_notes
ORDER BY priority ASC, date_modified DESC
""")
            
            notes = cursor.fetchall()
            
            if not notes:
                return ["No maintenance notes to export"]
            
            # Generate export filename
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            export_dir = os.path.dirname(self.db_path)
            export_file = os.path.join(export_dir, "maintenance_notes_export_" + timestamp + ".txt")
            
            # Priority labels
            priority_labels = {
                0: "COMPLETED",
                1: "IN PROGRESS",
                2: "TESTING",
                3: "IDLE - High Priority",
                4: "IDLE - High Priority",
                5: "IDLE - Medium Priority",
                6: "IDLE - Medium Priority",
                7: "IDLE - Low Priority",
                8: "IDLE - Low Priority",
                9: "IDLE - Lowest Priority"
            }
            
            # Write to file
            lines = []
            lines.append("MAINTENANCE NOTES EXPORT")
            lines.append("=" * 80)
            lines.append("Exported: " + datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
            lines.append("Total Notes: " + str(len(notes)))
            lines.append("=" * 80)
            lines.append("")
            
            current_priority = None
            for note in notes:
                note_id, note_text, date_created, date_modified, priority, title = note
                
                # Priority section header
                if priority != current_priority:
                    if current_priority is not None:
                        lines.append("")
                    current_priority = priority
                    priority_label = priority_labels.get(priority, 'IDLE')
                    lines.append("Priority " + str(priority) + ": " + priority_label)
                    lines.append("-" * 80)
                
                # Note details
                modified = date_modified if date_modified else date_created
                modified_str = modified.split('.')[0] if modified else "Unknown"
                
                lines.append("ID: " + str(note_id) + " | Modified: " + modified_str)
                
                # Handle multi-line notes
                note_lines = note_text.strip().split('\\n')
                if len(note_lines) == 1:
                    lines.append("Note: " + note_lines[0])
                else:
                    lines.append("Note:")
                    for i, line in enumerate(note_lines, 1):
                        lines.append("  " + str(i) + ". " + line)
                lines.append("")
            
            # Write all lines to file
            with open(export_file, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines))
            
            logging.info("Exported " + str(len(notes)) + " maintenance notes to " + export_file)
            
            return [
                "Successfully exported " + str(len(notes)) + " notes",
                "File: " + export_file
            ]
            
        except Exception as e:
            logging.error("Error exporting maintenance notes: " + str(e))
            return ["Error exporting maintenance notes: " + str(e)]


class StatusController:
    """Status controller with real-time progress from worker thread."""
    
    def __init__(self, status_label, spinner_label, input_field, root, normal_font, bold_font):
        self.status_label = status_label
        self.spinner_label = spinner_label
        self.input_field = input_field
        self.root = root
        self.normal_font = normal_font
        self.bold_font = bold_font
        
        self.state = "ready"
        self.spinner_active = False
        self.spinner_timer = None
        self.spinner_frames = ['|', '/', '-', '\\']
        self.spinner_index = 0
        self.original_input_text = ""
        
    def set_ready(self):
        """Set to ready state."""
        self.state = "ready"
        self.stop_spinner()
        self.status_label.config(text="", bg="black", fg="#00FF00", font=self.normal_font)
        self.input_field.bind("<Key>", lambda e: None)
        self.input_field.config(state="normal", cursor="xterm", insertwidth=1, insertontime=600)  # Restore cursor visibility and blinking
        self.input_field.delete(0, 'end')  # Clear spinner text
        
    def set_lock(self, command=""):
        """Set to lock state - FIXED: cursor no longer flashes, Lock text is bold."""
        self.state = "lock"
        self.original_input_text = command
        self.status_label.config(text="Lock", bg="black", fg="#00FF00", font=self.bold_font)
        self.input_field.bind("<Key>", lambda e: "break")
        self.input_field.config(cursor="none", insertwidth=0, insertontime=0)  # Hide cursor and disable blinking during lock
        self.start_spinner()
        
    def update_progress(self, progress_text: str):
        """Update progress display - FIXED: Lock text remains bold."""
        if self.state == "lock":
            self.status_label.config(text=f"Lock | {progress_text}", bg="black", fg="#00FF00", font=self.bold_font)
        
    def set_results(self, current_page, total_pages, total_results):
        """Set to results state - FIXED: restores normal font."""
        self.state = "results"
        self.stop_spinner()
        self.input_field.bind("<Key>", lambda e: None)
        self.input_field.config(state="normal")
        self.input_field.delete(0, 'end')  # Clear spinner text
        self.input_field.config(cursor="xterm", insertwidth=1, insertontime=600)  # Restore cursor with blinking
        
        if total_pages > 1:
            status_text = f"Page {current_page}/{total_pages} | n=next p=prev g[num]=goto"
        else:
            status_text = ""
        self.status_label.config(text=status_text, bg="black", fg="#00FF00", font=self.normal_font)
        
    def start_spinner(self):
        """Start spinner animation."""
        if not self.spinner_active:
            self.spinner_active = True
            self.spinner_index = 0
            self._update_spinner()
    
    def _update_spinner(self):
        """Update spinner frame."""
        if not self.spinner_active:
            return
            
        frame = self.spinner_frames[self.spinner_index % 4]
        if self.original_input_text:
            self.input_field.delete(0, 'end')
            self.input_field.insert(0, self.original_input_text + frame)
        self.spinner_index += 1
        
        if self.spinner_active:
            self.spinner_timer = self.root.after(150, self._update_spinner)
    
    def stop_spinner(self):
        """Stop spinner animation."""
        self.spinner_active = False
        if self.spinner_timer:
            self.root.after_cancel(self.spinner_timer)
            self.spinner_timer = None
        self.spinner_label.config(text="")


class TerminalGUI:
    """Fullscreen terminal GUI with threaded database operations, dynamic display, and wishlist/watchlist support."""

    def __init__(self, root):
        """Initialize the terminal GUI."""
        self.root = root
        self.root.attributes('-fullscreen', True)
        self.root.configure(bg='black')
        self.output_lines = []
        self.current_page = 0
        self.lines_per_page = 42  # Will be calculated dynamically
        self.version = VERSION  # Use global VERSION constant
        
        # Global list buffer system
        self.buffer_command = ""  # Command that generated last list
        
        # Initialize command tracking
        self._last_command = ""
        self.last_search_base = None  # Persistent storage for shorthand commands
        self.last_scan_filter = None  # Persistent storage for scan/plex filter ('movie', 'series', or None)
        
        # Dynamic display components
        self.command_context = CommandContext()
        self.max_display_lines = 800  # Threshold for clearing screen
        self.error_lines = []  # Track error messages for removal on success
        
        logging.info("GUI v5.4.9 initialized - Filter persistence via GUI state (correct architecture)")
        # Initialize persistent caches (survive between commands)
        self.plex_season_cache = {}  # {series_title: {season: [episodes]}}
        self.tmdb_season_cache = {}  # {series_title: total_seasons}
        self.season_comparison_cache = {}  # {series_title: {on_server, available, missing}}
        self._caches_built = False  # Track if caches are valid

        # Threading components
        self.progress_queue = queue.Queue(maxsize=100)
        self.result_queue = queue.Queue(maxsize=10)
        self.db_worker = None
        self.worker_thread = None

        # Initialize database path - flexible for network drives
        try:
            # Try to use the mapped drive path if available
            mapped_db_folder = 'A:\\database'
            if os.path.exists(mapped_db_folder):
                self.db_path = os.path.join(mapped_db_folder, 'movies_series.db')
                logging.info(f"Using mapped drive database: {self.db_path}")
            else:
                # Fallback: use script directory
                script_dir = os.path.dirname(os.path.abspath(__file__))
                db_folder = os.path.join(script_dir, 'database')
                os.makedirs(db_folder, exist_ok=True)
                self.db_path = os.path.join(db_folder, 'movies_series.db')
                logging.info(f"Using local database: {self.db_path}")
            
            if not os.path.exists(self.db_path):
                logging.error(f"Database not found at: {self.db_path}")
        except Exception as e:
            logging.error(f"Failed to setup database path: {e}")
            self.db_path = None

        # Colors and fonts
        self.font = ("Courier New", 14)
        self.status_font_normal = ("Courier New", 12)
        self.status_font_bold = ("Courier New", 12, "bold")
        self.fg_color = "#00FF00"
        self.bg_color = "black"

        # Header
        self.header = tk.Label(root, text="", font=("Courier New", 16, "bold"),
                               fg=self.fg_color, bg=self.bg_color, anchor="center")
        self.header.pack(fill="x", padx=10, pady=5)
        self.update_header()

        # Output area
        self.output = tk.Text(root, font=self.font, fg=self.fg_color, bg=self.bg_color,
                              wrap="word", borderwidth=0, highlightthickness=0, insertwidth=0)
        self.output.pack(fill="both", expand=True, padx=2, pady=1)
        self.output.config(state="disabled")

        # Configure text tags for bold formatting
        self.output.tag_configure("bold_title", font=("Courier New", 14, "bold"), foreground="#00FFFF")
        self.output.tag_configure("bold_watched", font=("Courier New", 14, "bold"), foreground="#00FF00")
        self.output.tag_configure("bold_note_id", font=("Courier New", 14, "bold"), foreground="#FFFF00")
        self.output.tag_configure("bold_maint_title", font=("Courier New", 14, "bold"), foreground="#FFFF00")
        self.output.tag_configure("green_text", font=("Courier New", 14), foreground="#00FF00")
        self.output.tag_configure("normal", font=("Courier New", 14), foreground="#00FF00")
        self.output.tag_configure("watched_cyan", font=("Courier New", 14, "bold"), 
                                 foreground="#00FFFF")
        self.output.tag_configure("strikethrough_title", font=("Courier New", 14, "bold"), 
                                 foreground="#808080", overstrike=True)
        self.output.tag_configure("red_dislike", font=("Courier New", 14, "bold"), foreground="#FF0000")
        self.output.tag_configure("blue_plex", font=("Courier New", 14, "bold"), foreground="#1E90FF")
        self.output.tag_configure("white_investigate", font=("Courier New", 14), foreground="#FFFFFF")
        self.output.tag_configure("blink_text", font=("Courier New", 14, "bold"), foreground="#FFFF00")  # PHASE 5: Blinking yellow text
        
        # Season status indicators
        self.output.tag_configure("season_complete", font=("Courier New", 14), foreground="#00FF00")  # Green: all seasons
        self.output.tag_configure("season_new", font=("Courier New", 14, "bold"), foreground="#FFFF00")  # Yellow: new season available
        self.output.tag_configure("season_incomplete", font=("Courier New", 14), foreground="#FF6666")  # Red: missing episodes
        self.output.tag_configure("season_unavailable", font=("Courier New", 14), foreground="#808080")  # Gray: no data

        # Input frame
        self.input_frame = tk.Frame(root, bg=self.bg_color)
        self.input_frame.pack(fill="x", padx=10, pady=5)
        self.prompt = tk.Label(self.input_frame, text="> ", font=self.font,
                               fg=self.fg_color, bg=self.bg_color)
        self.prompt.pack(side="left")
        self.input = tk.Entry(self.input_frame, font=self.font, fg=self.fg_color, bg=self.bg_color,
                              insertbackground=self.fg_color, borderwidth=0, highlightthickness=0)
        self.input.pack(side="left", fill="x", expand=True)

        # Status frame
        self.status_frame = tk.Frame(root, bg=self.bg_color)
        self.status_frame.pack(fill="x", padx=10)
        self.status_label = tk.Label(self.status_frame, text="", font=self.status_font_normal,
                                     fg=self.fg_color, bg=self.bg_color, anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

        # Spinner label (positioned after input field on same line)
        self.spinner_label = tk.Label(self.input_frame, text="", font=self.font,
                                      fg=self.fg_color, bg=self.bg_color)
        self.spinner_label.pack(side="left")

        # Status controller
        self.status_controller = StatusController(self.status_label, self.spinner_label, self.input, root, 
                                                   self.status_font_normal, self.status_font_bold)

        # Bind events
        self.input.bind("<Return>", self.process_command)
        self.root.bind("<KeyPress>", self.handle_keypress)
        self.root.bind("<Escape>", self.handle_escape_key)  # Direct escape binding
        self.root.focus_set()

        # Initialize display - calculate lines per page after widgets are created
        self.root.after(100, self.calculate_lines_per_page)  # Delay to ensure widgets are rendered
        
        # Perform startup checks
        self.root.after(150, self.perform_startup_checks)  # Run after display is ready

        # PHASE 5: Start blinking text timer
        self.blink_visible = True
        self.root.after(500, self.toggle_blink_visibility)

        # Start checking for worker results
        self.check_worker_results()

    def update_header(self):
        """Update header with current timestamp and version."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        header_text = f"Movie Database Terminal v{self.version} | {timestamp}"
        self.header.config(text=header_text)
        # Schedule next update
        self.root.after(1000, self.update_header)

    def calculate_lines_per_page(self):
        """Calculate lines per page based on window height."""
        try:
            self.root.update_idletasks()
            widget_height = self.output.winfo_height()
            if widget_height > 50:
                font_height = tkfont.Font(font=self.font).metrics("linespace")
                self.lines_per_page = max(10, widget_height // font_height - 2)
            else:
                self.lines_per_page = 42
        except:
            self.lines_per_page = 42

    def check_drive_smart(self):
        """
        Check drive SMART status with detailed information for database drive and Plex server drives.
        Returns tuple: (all_healthy: bool, db_drive_info: dict, plex_drives_info: list, other_drives: list)
        """
        database_drive_info = {}
        plex_drives_info = []
        other_drives = []
        all_healthy = True
        
        try:
            # Get Plex server paths from database
            plex_paths = []
            try:
                if self.db_path and os.path.exists(self.db_path):
                    conn = sqlite3.connect(self.db_path, timeout=5)
                    cursor = conn.cursor()
                    cursor.execute("SELECT folder_label, folder_path FROM plex_config")
                    plex_configs = cursor.fetchall()
                    plex_paths = [(label, path) for label, path in plex_configs if path]
                    conn.close()
            except Exception as e:
                logging.warning(f"Could not read Plex config: {e}")
            
            # Get database drive letter/path
            db_drive = None
            if self.db_path:
                if sys.platform.startswith('win'):
                    db_drive = os.path.splitdrive(self.db_path)[0]
                else:
                    db_drive = os.path.dirname(self.db_path)
            
            # Get Plex drive letters/paths
            plex_drives = []
            for label, path in plex_paths:
                if sys.platform.startswith('win'):
                    drive_letter = os.path.splitdrive(path)[0]
                    if drive_letter:
                        plex_drives.append((label, drive_letter, path))
                else:
                    plex_drives.append((label, os.path.dirname(path), path))
            
            is_windows = sys.platform.startswith('win')
            
            if is_windows:
                # Windows SMART check using wmic - get detailed info
                try:
                    # First, get volume labels for all drives
                    volume_labels = {}
                    try:
                        vol_result = subprocess.run(
                            ['wmic', 'logicaldisk', 'get', 'DeviceID,VolumeName', '/format:csv'],
                            capture_output=True,
                            text=True,
                            timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                        )
                        if vol_result.returncode == 0:
                            for line in vol_result.stdout.split('\n'):
                                if line.strip():
                                    parts = [p.strip() for p in line.split(',')]
                                    if len(parts) >= 3 and parts[1]:  # DeviceID exists
                                        device_id = parts[1]
                                        volume_name = parts[2] if len(parts) > 2 and parts[2] else ''
                                        volume_labels[device_id.upper()] = volume_name
                    except Exception as e:
                        logging.warning(f"Volume label check failed: {e}")
                    
                    # Get all drives with detailed information
                    result = subprocess.run(
                        ['wmic', 'diskdrive', 'get', 'DeviceID,Model,SerialNumber,Size,Status,InterfaceType', '/format:csv'],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                    )
                    
                    if result.returncode == 0:
                        lines = [line.strip() for line in result.stdout.split('\n') if line.strip()]
                        if len(lines) > 1:  # Skip header
                            for line in lines[1:]:  # Skip header
                                parts = [p.strip() for p in line.split(',')]
                                if len(parts) >= 6:
                                    node, device_id, interface, model, serial, size, status = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6]
                                    
                                    # Get physical disk number from DeviceID
                                    disk_num = None
                                    if 'PHYSICALDRIVE' in device_id.upper():
                                        disk_num = device_id.split('PHYSICALDRIVE')[-1]
                                    
                                    # Map to drive letters
                                    drive_letters = []
                                    drive_labels = []
                                    
                                    if disk_num is not None:
                                        try:
                                            # Get partition to logical disk mapping
                                            assoc_result = subprocess.run(
                                                ['wmic', 'path', 'win32_logicaldisktopartition', 'get', 'Antecedent,Dependent', '/format:csv'],
                                                capture_output=True,
                                                text=True,
                                                timeout=5,
                                                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                                            )
                                            
                                            if assoc_result.returncode == 0:
                                                for aline in assoc_result.stdout.split('\n'):
                                                    if f'Disk #{disk_num}' in aline:
                                                        match = re.search(r'DeviceID="([A-Z]:)"', aline)
                                                        if match:
                                                            letter = match.group(1)
                                                            if letter not in drive_letters:
                                                                drive_letters.append(letter)
                                                                # Get volume label for this drive
                                                                vol_label = volume_labels.get(letter.upper(), '')
                                                                if vol_label:
                                                                    drive_labels.append(f"{letter} ({vol_label})")
                                                                else:
                                                                    drive_labels.append(letter)
                                        except:
                                            pass
                                    
                                    # Parse size (bytes to GB)
                                    size_gb = 0
                                    try:
                                        if size and size.isdigit():
                                            size_gb = int(size) / (1024**3)
                                    except:
                                        pass
                                    
                                    drive_info = {
                                        'device': device_id,
                                        'model': model if model else 'Unknown',
                                        'serial': serial if serial else 'N/A',
                                        'size_gb': size_gb,
                                        'interface': interface if interface else 'Unknown',
                                        'status': status if status else 'Unknown',
                                        'is_healthy': status.upper() == 'OK' if status else True,
                                        'drive_letters': drive_letters,
                                        'drive_labels': drive_labels
                                    }
                                    
                                    # Check if this is the database drive
                                    is_db_drive = False
                                    if db_drive:
                                        for letter in drive_letters:
                                            if letter.upper() == db_drive.upper():
                                                is_db_drive = True
                                                break
                                    
                                    # Check if this is a Plex drive
                                    is_plex_drive = False
                                    plex_label = None
                                    for plabel, pdrive, ppath in plex_drives:
                                        for letter in drive_letters:
                                            if letter.upper() == pdrive.upper():
                                                is_plex_drive = True
                                                plex_label = plabel
                                                drive_info['plex_path'] = ppath
                                                break
                                        if is_plex_drive:
                                            break
                                    
                                    if is_db_drive:
                                        database_drive_info = drive_info
                                        if not drive_info['is_healthy']:
                                            all_healthy = False
                                    elif is_plex_drive:
                                        drive_info['plex_label'] = plex_label
                                        plex_drives_info.append(drive_info)
                                        if not drive_info['is_healthy']:
                                            all_healthy = False
                                    else:
                                        other_drives.append(drive_info)
                                        if not drive_info['is_healthy']:
                                            all_healthy = False
                    
                    # If we couldn't identify drives, do simple check
                    if not database_drive_info and db_drive:
                        vol_label = volume_labels.get(db_drive.upper(), '')
                        label_text = f"{db_drive} ({vol_label})" if vol_label else db_drive
                        if os.path.exists(os.path.dirname(self.db_path)):
                            database_drive_info = {
                                'device': db_drive,
                                'model': 'Unknown',
                                'serial': 'N/A',
                                'size_gb': 0,
                                'interface': 'Unknown',
                                'status': 'Accessible',
                                'is_healthy': True,
                                'drive_letters': [db_drive],
                                'drive_labels': [label_text]
                            }
                        else:
                            database_drive_info = {
                                'device': db_drive,
                                'model': 'Unknown',
                                'serial': 'N/A',
                                'size_gb': 0,
                                'interface': 'Unknown',
                                'status': 'Not Found',
                                'is_healthy': False,
                                'drive_letters': [db_drive],
                                'drive_labels': [label_text]
                            }
                            all_healthy = False
                    
                    # Check Plex drives if not found in main scan
                    for plabel, pdrive, ppath in plex_drives:
                        # Check if this Plex drive was already identified
                        found = False
                        for plex_drive in plex_drives_info:
                            if pdrive.upper() in [l.upper() for l in plex_drive.get('drive_letters', [])]:
                                found = True
                                break
                        
                        if not found:
                            # Add basic info for Plex drive
                            vol_label = volume_labels.get(pdrive.upper(), '')
                            label_text = f"{pdrive} ({vol_label})" if vol_label else pdrive
                            
                            if os.path.exists(ppath):
                                plex_drives_info.append({
                                    'device': pdrive,
                                    'model': 'Unknown',
                                    'serial': 'N/A',
                                    'size_gb': 0,
                                    'interface': 'Unknown',
                                    'status': 'Accessible',
                                    'is_healthy': True,
                                    'drive_letters': [pdrive],
                                    'drive_labels': [label_text],
                                    'plex_label': plabel,
                                    'plex_path': ppath
                                })
                            else:
                                plex_drives_info.append({
                                    'device': pdrive,
                                    'model': 'Unknown',
                                    'serial': 'N/A',
                                    'size_gb': 0,
                                    'interface': 'Unknown',
                                    'status': 'Not Found',
                                    'is_healthy': False,
                                    'drive_letters': [pdrive],
                                    'drive_labels': [label_text],
                                    'plex_label': plabel,
                                    'plex_path': ppath
                                })
                                all_healthy = False
                            
                except subprocess.TimeoutExpired:
                    database_drive_info = {
                        'device': db_drive if db_drive else 'Unknown',
                        'status': 'Timeout',
                        'is_healthy': False
                    }
                    all_healthy = False
                except Exception as e:
                    logging.warning(f"WMIC check failed: {e}")
                    # Fallback
                    if self.db_path and os.path.exists(os.path.dirname(self.db_path)):
                        database_drive_info = {
                            'device': db_drive if db_drive else 'Database Drive',
                            'status': 'Accessible',
                            'is_healthy': True
                        }
                    else:
                        database_drive_info = {
                            'device': db_drive if db_drive else 'Database Drive',
                            'status': 'Not Found',
                            'is_healthy': False
                        }
                        all_healthy = False
            
            else:
                # Linux/Unix SMART check using smartctl - detailed info
                try:
                    # Try to find smartctl
                    smartctl_path = None
                    for path in ['/usr/sbin/smartctl', '/sbin/smartctl', 'smartctl']:
                        try:
                            result = subprocess.run(
                                [path, '--version'],
                                capture_output=True,
                                timeout=5
                            )
                            if result.returncode == 0:
                                smartctl_path = path
                                break
                        except:
                            continue
                    
                    def get_drive_info(target_path, label):
                        """Helper to get detailed drive info for a path."""
                        try:
                            # Use df to find the device
                            df_result = subprocess.run(
                                ['df', target_path],
                                capture_output=True,
                                text=True,
                                timeout=5
                            )
                            if df_result.returncode != 0:
                                return None
                            
                            lines = df_result.stdout.strip().split('\n')
                            if len(lines) <= 1:
                                return None
                            
                            device = lines[1].split()[0]
                            # Extract base device (remove partition number)
                            base_device = re.sub(r'[0-9]+$', '', device)
                            # Handle nvme devices (nvme0n1p1 -> nvme0n1)
                            base_device = re.sub(r'p[0-9]+$', '', base_device)
                            
                            # Get volume label if available
                            volume_label = ''
                            try:
                                label_result = subprocess.run(
                                    ['lsblk', '-no', 'LABEL', device],
                                    capture_output=True,
                                    text=True,
                                    timeout=5
                                )
                                if label_result.returncode == 0:
                                    volume_label = label_result.stdout.strip()
                            except:
                                pass
                            
                            if not smartctl_path:
                                # No smartctl, return basic info
                                return {
                                    'device': base_device,
                                    'volume_label': volume_label,
                                    'status': 'Accessible',
                                    'is_healthy': True,
                                    'label': label
                                }
                            
                            # Get detailed SMART info
                            smart_result = subprocess.run(
                                [smartctl_path, '-a', base_device],
                                capture_output=True,
                                text=True,
                                timeout=15
                            )
                            
                            output = smart_result.stdout
                            
                            # Parse SMART output
                            model = 'Unknown'
                            serial = 'N/A'
                            capacity = 0
                            health = 'Unknown'
                            temperature = 'N/A'
                            power_on_hours = 'N/A'
                            
                            for line in output.split('\n'):
                                if 'Device Model:' in line or 'Model Number:' in line:
                                    model = line.split(':', 1)[1].strip()
                                elif 'Serial Number:' in line or 'Serial number:' in line:
                                    serial = line.split(':', 1)[1].strip()
                                elif 'User Capacity:' in line:
                                    match = re.search(r'\[(.*?)\]', line)
                                    if match:
                                        capacity_str = match.group(1)
                                        gb_match = re.search(r'([\d.]+)\s*GB', capacity_str)
                                        if gb_match:
                                            capacity = float(gb_match.group(1))
                                elif 'SMART overall-health' in line or 'SMART Health Status:' in line:
                                    if 'PASSED' in line.upper():
                                        health = 'OK'
                                    else:
                                        health = 'Warning'
                                elif 'Temperature_Celsius' in line or 'Temperature:' in line:
                                    parts = line.split()
                                    for i, part in enumerate(parts):
                                        if part.isdigit() and i > 0:
                                            temperature = f"{part}°C"
                                            break
                                elif 'Power_On_Hours' in line:
                                    parts = line.split()
                                    for part in parts:
                                        if part.isdigit():
                                            power_on_hours = part
                                            break
                            
                            is_healthy = health == 'OK'
                            return {
                                'device': base_device,
                                'model': model,
                                'serial': serial,
                                'size_gb': capacity,
                                'status': health,
                                'temperature': temperature,
                                'power_on_hours': power_on_hours,
                                'is_healthy': is_healthy,
                                'volume_label': volume_label,
                                'label': label
                            }
                            
                        except Exception as e:
                            logging.warning(f"Drive info check failed for {target_path}: {e}")
                            return None
                    
                    # Check database drive
                    if self.db_path:
                        db_info = get_drive_info(os.path.dirname(self.db_path), 'Database')
                        if db_info:
                            database_drive_info = db_info
                            if not db_info['is_healthy']:
                                all_healthy = False
                        else:
                            database_drive_info = {
                                'device': 'Unknown',
                                'status': 'Accessible' if os.path.exists(os.path.dirname(self.db_path)) else 'Not Found',
                                'is_healthy': True if os.path.exists(os.path.dirname(self.db_path)) else False,
                                'label': 'Database'
                            }
                            if not database_drive_info['is_healthy']:
                                all_healthy = False
                    
                    # Check Plex drives
                    for plabel, pdrive, ppath in plex_drives:
                        plex_info = get_drive_info(ppath, plabel)
                        if plex_info:
                            plex_info['plex_label'] = plabel
                            plex_info['plex_path'] = ppath
                            plex_drives_info.append(plex_info)
                            if not plex_info['is_healthy']:
                                all_healthy = False
                        else:
                            plex_drives_info.append({
                                'device': 'Unknown',
                                'status': 'Accessible' if os.path.exists(ppath) else 'Not Found',
                                'is_healthy': True if os.path.exists(ppath) else False,
                                'plex_label': plabel,
                                'plex_path': ppath
                            })
                            if not plex_drives_info[-1]['is_healthy']:
                                all_healthy = False
                            
                except subprocess.TimeoutExpired:
                    database_drive_info = {
                        'device': 'Database Drive',
                        'status': 'Timeout',
                        'is_healthy': False,
                        'label': 'Database'
                    }
                    all_healthy = False
                except Exception as e:
                    logging.warning(f"smartctl check failed: {e}")
                    database_drive_info = {
                        'device': 'Database Drive',
                        'status': 'Accessible' if self.db_path and os.path.exists(os.path.dirname(self.db_path)) else 'Not Found',
                        'is_healthy': True if self.db_path and os.path.exists(os.path.dirname(self.db_path)) else False,
                        'label': 'Database'
                    }
                    if not database_drive_info['is_healthy']:
                        all_healthy = False
        
        except Exception as e:
            logging.error(f"Drive SMART check error: {e}")
            database_drive_info = {
                'device': 'Database Drive',
                'status': f'Error: {str(e)}',
                'is_healthy': False,
                'label': 'Database'
            }
            all_healthy = False
        
        # Ensure we have at least basic info
        if not database_drive_info:
            database_drive_info = {
                'device': 'Database Drive',
                'status': 'Unknown',
                'is_healthy': True,
                'label': 'Database'
            }
        
        return all_healthy, database_drive_info, plex_drives_info, other_drives

    def perform_startup_checks(self):
        """Perform startup checks for database and system health."""
        try:
            # Set lock status during startup checks
            self.status_controller.set_lock("Initializing")
            self.root.update()  # Force GUI update to show lock status
            
            checks_passed = True
            
            self.add_output("Movie Database Terminal v{} Initializing...".format(self.version))
            self.add_output("")
            
            # 1. Drive SMART Health Check
            self.add_output("Checking drive health (SMART)...")
            self.status_controller.update_progress("Checking drive health")
            self.root.update()  # Update GUI to show progress
            
            all_drives_healthy, db_drive_info, plex_drives_info, other_drives = self.check_drive_smart()
            
            # Display detailed database drive info
            if db_drive_info:
                device_name = db_drive_info.get('device', 'Unknown')
                status = db_drive_info.get('status', 'Unknown')
                is_healthy = db_drive_info.get('is_healthy', True)
                
                # Show status indicator
                indicator = "✓" if is_healthy else "✗"
                
                # Build drive label display
                drive_display = device_name
                if 'drive_labels' in db_drive_info and db_drive_info['drive_labels']:
                    drive_display = ', '.join(db_drive_info['drive_labels'])
                elif 'volume_label' in db_drive_info and db_drive_info['volume_label']:
                    drive_display = "{} ({})".format(device_name, db_drive_info['volume_label'])
                
                self.add_output("{} Database Drive: {}".format(indicator, drive_display))
                
                # Show detailed info if available
                if 'model' in db_drive_info and db_drive_info['model'] != 'Unknown':
                    self.add_output("  Model: {}".format(db_drive_info['model']))
                
                if 'serial' in db_drive_info and db_drive_info['serial'] != 'N/A':
                    self.add_output("  Serial: {}".format(db_drive_info['serial']))
                
                if 'size_gb' in db_drive_info and db_drive_info['size_gb'] > 0:
                    self.add_output("  Capacity: {:.1f} GB".format(db_drive_info['size_gb']))
                
                if 'interface' in db_drive_info and db_drive_info['interface'] != 'Unknown':
                    self.add_output("  Interface: {}".format(db_drive_info['interface']))
                
                if 'temperature' in db_drive_info and db_drive_info['temperature'] != 'N/A':
                    self.add_output("  Temperature: {}".format(db_drive_info['temperature']))
                
                if 'power_on_hours' in db_drive_info and db_drive_info['power_on_hours'] != 'N/A':
                    hours = db_drive_info['power_on_hours']
                    try:
                        hours_int = int(hours)
                        days = hours_int // 24
                        self.add_output("  Power-On Time: {} hours ({} days)".format(hours, days))
                    except:
                        self.add_output("  Power-On Time: {} hours".format(hours))
                
                self.add_output("  Health Status: {}".format(status))
                
                if not is_healthy:
                    checks_passed = False
            
            # Display Plex server drives
            if plex_drives_info:
                self.add_output("")
                self.add_output("Plex Server Drives:")
                for plex_drive in plex_drives_info:
                    device_name = plex_drive.get('device', 'Unknown')
                    status = plex_drive.get('status', 'Unknown')
                    is_healthy = plex_drive.get('is_healthy', True)
                    plex_label = plex_drive.get('plex_label', 'Media')
                    plex_path = plex_drive.get('plex_path', '')
                    
                    # Show status indicator
                    indicator = "✓" if is_healthy else "✗"
                    
                    # Build drive label display
                    drive_display = device_name
                    if 'drive_labels' in plex_drive and plex_drive['drive_labels']:
                        drive_display = ', '.join(plex_drive['drive_labels'])
                    elif 'volume_label' in plex_drive and plex_drive['volume_label']:
                        drive_display = "{} ({})".format(device_name, plex_drive['volume_label'])
                    
                    self.add_output("{} Plex [{}]: {}".format(indicator, plex_label, drive_display))
                    self.add_output("  Path: {}".format(plex_path))
                    
                    # Show detailed info if available
                    if 'model' in plex_drive and plex_drive['model'] != 'Unknown':
                        self.add_output("  Model: {}".format(plex_drive['model']))
                    
                    if 'serial' in plex_drive and plex_drive['serial'] != 'N/A':
                        self.add_output("  Serial: {}".format(plex_drive['serial']))
                    
                    if 'size_gb' in plex_drive and plex_drive['size_gb'] > 0:
                        self.add_output("  Capacity: {:.1f} GB".format(plex_drive['size_gb']))
                    
                    if 'interface' in plex_drive and plex_drive['interface'] != 'Unknown':
                        self.add_output("  Interface: {}".format(plex_drive['interface']))
                    
                    if 'temperature' in plex_drive and plex_drive.get('temperature', 'N/A') != 'N/A':
                        self.add_output("  Temperature: {}".format(plex_drive['temperature']))
                    
                    if 'power_on_hours' in plex_drive and plex_drive.get('power_on_hours', 'N/A') != 'N/A':
                        hours = plex_drive['power_on_hours']
                        try:
                            hours_int = int(hours)
                            days = hours_int // 24
                            self.add_output("  Power-On Time: {} hours ({} days)".format(hours, days))
                        except:
                            self.add_output("  Power-On Time: {} hours".format(hours))
                    
                    self.add_output("  Health Status: {}".format(status))
                    
                    if not is_healthy:
                        checks_passed = False
            
            # Display other drives briefly if any
            if other_drives:
                self.add_output("")
                self.add_output("Other Physical Drives:")
                for drive in other_drives:
                    device = drive.get('device', 'Unknown')
                    status = drive.get('status', 'Unknown')
                    is_healthy = drive.get('is_healthy', True)
                    indicator = "✓" if is_healthy else "✗"
                    
                    drive_desc = device
                    if 'model' in drive and drive['model'] != 'Unknown':
                        drive_desc = "{} ({})".format(device, drive['model'])
                    elif 'drive_labels' in drive and drive['drive_labels']:
                        drive_desc = ', '.join(drive['drive_labels'])
                    elif 'volume_label' in drive and drive['volume_label']:
                        drive_desc = "{} ({})".format(device, drive['volume_label'])
                    
                    self.add_output("  {} {}: {}".format(indicator, drive_desc, status))
                    
                    if not is_healthy:
                        checks_passed = False
            
            if not all_drives_healthy:
                self.add_output("")
                self.add_output("⚠ Drive health warnings detected - monitor drive status")
            
            if hasattr(self, 'plex_season_cache') and hasattr(self, 'tmdb_season_cache'):
                if self.plex_season_cache and self.tmdb_season_cache:
                    self.add_output("")
                    self.add_output("Comparing season availability...")
                    self.status_controller.update_progress("Comparing seasons")
                    self.root.update()
                    
                    try:
                        missing_count = self._compare_season_availability()
                        if missing_count > 0:
                            self.add_output(f"✓ Season comparison complete: {missing_count} series with new seasons available")
                        else:
                            self.add_output("✓ Season comparison complete: All series up to date")
                    except Exception as e:
                        logging.error(f"Season comparison failed: {e}")
                        self.add_output(f"⚠ Season comparison failed: {str(e)}")

            self.add_output("")
            self.add_output("Checking database connection...")
            self.status_controller.update_progress("Checking database")
            self.root.update()  # Update GUI to show progress
            if not self.db_path or not os.path.exists(self.db_path):
                self.add_output("✗ Database file not found: {}".format(self.db_path if self.db_path else "No path set"))
                checks_passed = False
            else:
                try:
                    test_conn = sqlite3.connect(self.db_path, timeout=5)
                    test_cursor = test_conn.cursor()
                    test_cursor.execute("SELECT 1")
                    test_conn.close()
                    self.add_output("✓ Database connection successful")
                    self.add_output("  Path: {}".format(self.db_path))
                except Exception as e:
                    self.add_output("✗ Database connection failed: {}".format(str(e)))
                    checks_passed = False
            
            # 3. Database Health Check
            if checks_passed:
                self.add_output("")
                self.add_output("Checking database health...")
                self.status_controller.update_progress("Checking database health")
                self.root.update()  # Update GUI to show progress
                try:
                    test_conn = sqlite3.connect(self.db_path, timeout=5)
                    test_cursor = test_conn.cursor()
                    
                    # Check core tables
                    core_tables = ['content', 'actors', 'directors', 'genres', 'user_notes', 
                                   'user_wishlist', 'user_watched_movies', 'user_watched_series']
                    all_tables_ok = True
                    
                    for table in core_tables:
                        try:
                            test_cursor.execute("SELECT COUNT(*) FROM {}".format(table))
                            count = test_cursor.fetchone()[0]
                            if table == 'content' and count == 0:
                                self.add_output("✗ Table '{}' is empty".format(table))
                                all_tables_ok = False
                        except sqlite3.Error:
                            self.add_output("✗ Table '{}' missing or corrupted".format(table))
                            all_tables_ok = False
                            checks_passed = False
                    
                    if all_tables_ok:
                        # Get total content count
                        test_cursor.execute("SELECT COUNT(*) FROM content")
                        total_content = test_cursor.fetchone()[0]
                        self.add_output("✓ Database health check passed")
                        self.add_output("  Total content: {:,} items".format(total_content))
                    
                    test_conn.close()
                except Exception as e:
                    self.add_output("✗ Database health check failed: {}".format(str(e)))
                    checks_passed = False
            
            # 4. Storage Health Check
            if checks_passed:
                self.add_output("")
                self.add_output("Checking storage health...")
                self.status_controller.update_progress("Checking storage")
                self.root.update()  # Update GUI to show progress
                try:
                    db_dir = os.path.dirname(self.db_path)
                    
                    # Check available space
                    import shutil
                    total, used, free = shutil.disk_usage(db_dir)
                    free_gb = free // (2**30)  # Convert to GB
                    
                    if free_gb < 1:
                        self.add_output("⚠ Low disk space: {:.1f} GB free".format(free / (2**30)))
                    else:
                        self.add_output("✓ Storage health check passed")
                        self.add_output("  Free space: {:.1f} GB".format(free / (2**30)))
                    
                    # Test read/write access
                    test_file = os.path.join(db_dir, '.gui_test_write')
                    try:
                        with open(test_file, 'w') as f:
                            f.write('test')
                        os.remove(test_file)
                        self.add_output("  Read/Write: OK")
                    except Exception as e:
                        self.add_output("✗ Write access failed: {}".format(str(e)))
                        checks_passed = False
                        
                except Exception as e:
                    self.add_output("⚠ Storage check warning: {}".format(str(e)))
            
            # Final status
            self.add_output("")
            if checks_passed:
                self.add_output("Movie Database Terminal v{} Ready".format(self.version))
                self.add_output("Type 'help' for command reference")
                self.status_controller.set_ready()
            else:
                self.add_output("System checks failed - some features may not work correctly")
                self.add_output("Type 'healthcheck' for detailed diagnostics")
                self.status_controller.set_ready()  # Terminal is still usable
            
            self.add_output("")
            self.print_data(self.output_lines, force_page_1=True)
            
        except Exception as e:
            logging.error("Startup checks failed: {}".format(e))
            self.add_output("✗ Startup checks encountered an error: {}".format(str(e)))
            self.add_output("")
            self.add_output("Movie Database Terminal v{} Ready (with warnings)".format(self.version))
            self.add_output("Type 'help' for command reference")
            self.add_output("")
            self.print_data(self.output_lines, force_page_1=True)
            self.status_controller.set_ready()

    def handle_escape_key(self, event=None):
        """Handle Escape key - priority handler that bypasses input lock."""
        try:
            # If locked, cancel operation
            if self.status_controller.state == "lock":
                if self.worker_thread and self.worker_thread.is_alive() and self.db_worker:
                    self.db_worker.stop()
                    self.clear_output()
                    self.add_output("Cancellation requested (Escape pressed)")
                    self.add_output("Note: SQLite queries cannot be interrupted mid-execution")
                    self.add_output("The operation will stop after current query completes...")
                    self.print_data(self.output_lines, force_page_1=True)
                    self.status_controller.set_ready()
                    return "break"  # Prevent further processing
            else:
                # Toggle fullscreen when not locked
                self.root.attributes('-fullscreen', False)
                self.root.after(100, lambda: self.root.attributes('-fullscreen', True))
        except Exception as e:
            logging.error(f"Escape key error: {e}")
        return "break"
    
    def handle_keypress(self, event):
        """Handle special key combinations."""
        try:
            if event.keysym == "Escape":
                # Handled by handle_escape_key
                pass
                # Handled by handle_escape_key
                pass
            elif event.keysym == "F11":
                self.root.attributes('-fullscreen', not self.root.attributes('-fullscreen'))
            elif event.state & 0x4 and event.keysym.lower() == 'c':  # Ctrl+C
                if self.worker_thread and self.worker_thread.is_alive() and self.db_worker:
                    self.db_worker.stop()
                    self.add_output("Search cancelled by user (Ctrl+C)")
                    self.status_controller.set_ready()
        except Exception as e:
            logging.error(f"Key handling error: {e}")

    def process_command(self, event=None):
        """Process user command input."""
        try:
            command = self.input.get().strip()
            if not command:
                return

            self.input.delete(0, tk.END)
            logging.info(f"Processing command: {command}")

            # Store the command for the context system
            self._last_command = command

            # Handle special commands first
            if command.lower() == "cls":
                self.clear_output()
                return
            elif command.lower() == "exit":
                self.quit_application()
                return
            elif command.lower() == "min":
                self.root.iconify()
                return
            elif command.lower() == "x":
                self.recall_buffer()
                return

            # Handle pagination commands when in results mode
            if hasattr(self, 'output_lines') and self.output_lines:
                if command.lower() == "n":
                    self.next_page()
                    return
                elif command.lower() == "p":
                    self.prev_page()
                    return
                elif command.lower().startswith("g"):
                    try:
                        page_num = int(command[1:])
                        self.goto_page(page_num)
                        return
                    except (ValueError, IndexError):
                        pass

            # Start database worker for other commands
            self.start_database_worker(command)

        except Exception as e:
            logging.error(f"Command processing error: {e}")
            self.add_output(f"Error processing command: {str(e)}")

    def handle_command_results(self, results: List[str], filters: List[Dict[str, str]], last_search_base: Optional[str] = None):
        """Handle results from database worker with smart display logic."""
        try:
            if not results:
                self.add_output("No results returned")
                return
            
            # Check for folder picker signal
            if results and results[0] == "__FOLDER_PICKER__":
                self._open_plex_folder_picker()
                return

            # CRITICAL: Detect errors FIRST, before any display decisions
            is_error = False
            if results and len(results) <= 5:
                error_keywords = [
                    "Invalid", "Error", "Unknown command", "must specify", 
                    "Multiple matches", "No content found", "No results found",
                    "requires", "Specify", "not found", "Failed", "cannot", "Missing"
                ]
                first_line = results[0] if results else ""
                is_error = any(keyword in first_line for keyword in error_keywords)
            
            # Handle errors WITHOUT clearing screen
            if is_error:
                # Remove previous error if exists
                if hasattr(self, 'error_lines') and self.error_lines:
                    for _ in range(len(self.error_lines)):
                        if self.output_lines:
                            self.output_lines.pop()
                    self.error_lines = []
                
                # Add new error
                self.error_lines = results
                for line in results:
                    self.add_output(line)
                
                # Redisplay without clearing, keep same page
                self.print_data(self.output_lines, page=self.current_page, line_by_line=False)
                self.status_controller.set_ready()
                return
            
            # Clear previous errors on successful command
            if hasattr(self, 'error_lines') and self.error_lines:
                for _ in range(len(self.error_lines)):
                    if self.output_lines:
                        self.output_lines.pop()
                self.error_lines = []

            # Get the current command from stored value
            current_command = getattr(self, '_last_command', '')
            
            # Store the search base for next shorthand command
            if last_search_base:
                self.last_search_base = last_search_base
                logging.debug(f"Stored search base for shorthand: {last_search_base}")
            
            # Update command context
            self.command_context.update(current_command, filters, len(results))
            
            # Extract and store displayed content IDs for dynamic update detection
            displayed_ids = []
            for line in results:
                if '| ID: ' in line:
                    try:
                        id_part = line.split('| ID: ')[1].split(' |')[0].strip()
                        displayed_ids.append(id_part)
                    except:
                        pass
            self.command_context.displayed_content_ids = displayed_ids
            logging.debug(f'Stored {len(displayed_ids)} content IDs for dynamic update detection')
            
            # Get display decision
            display_action = self.command_context.get_display_decision()
            
            logging.info(f"Display decision: {display_action} for command: {current_command}")
            
            # Save command to buffer for ALL list displays
            if display_action in ['clear', 'update']:
                self.save_to_buffer(current_command)
            
            # Execute display action with pagination reset
            if display_action == 'clear':
                self.clear_output()
                self.current_page = 0  # Reset pagination
                for line in results:
                    self.add_output(line)
            elif display_action == 'append':
                self.add_output("")  # Add spacing
                self.add_output("=" * 60)
                for line in results:
                    self.add_output(line)
            elif display_action == 'update':
                # For update actions, refresh display while preserving page
                # Don't reset page for maintenance note operations
                is_maint_note = current_command.startswith(('add/note/maint', 'edit/note/maint', 'del/note/maint'))
                
                if is_maint_note:
                    # Preserve page for maintenance notes
                    saved_page = self.current_page
                    self.clear_output()
                    for line in results:
                        self.add_output(line)
                    self.current_page = saved_page
                else:
                    # Regular updates reset to page 1
                    self.clear_output()
                    self.current_page = 0
                    for line in results:
                        self.add_output(line)
            
            # Track current display lines for smart clearing
            self.command_context.current_display_lines = len(self.output_lines)
            
            # Display results using print_data method
            self.print_data(self.output_lines, force_page_1=True, line_by_line=True)

        except Exception as e:
            logging.error(f"Error handling command results: {e}")
            self.add_output(f"Error displaying results: {str(e)}")

    def print_data(self, data_array, page=0, force_page_1=False, line_by_line=False, typewriter_mode=False):
        """Display data with optional line-by-line and typewriter effects."""
        self.output_lines = data_array
        
        if force_page_1:
            page = 0
        
        self.current_page = page
        
        # Simple line-based pagination - same for all content types
        start_line = page * self.lines_per_page
        end_line = start_line + self.lines_per_page
        total_pages = (len(data_array) - 1) // self.lines_per_page + 1 if data_array else 1
        
        self.output.config(state="normal")
        self.output.delete("1.0", "end")
        
        if data_array == ["Terminal cleared."]:
            self.output.config(state="disabled")
            return
        
        # Get current page lines
        current_page_data = self.output_lines[start_line:end_line]
        
        # SMART PAGINATION: Detect and prevent note splitting
        if any('MAINT_NOTE_START' in line for line in current_page_data):
            # This page contains maintenance notes - check for splits
            paginated_data = []
            i = 0
            
            while i < len(current_page_data):
                line = current_page_data[i]
                
                # Found start of a note block
                if line == 'MAINT_NOTE_START':
                    # Find the end of this note block
                    note_block = []
                    j = i + 1
                    
                    while j < len(current_page_data) and current_page_data[j] != 'MAINT_NOTE_END':
                        note_block.append(current_page_data[j])
                        j += 1
                    
                    # Calculate if note fits on remaining page
                    current_page_lines = len(paginated_data)
                    remaining_lines = self.lines_per_page - current_page_lines
                    note_size = len(note_block) + 2  # +2 for markers
                    
                    if note_size > remaining_lines and current_page_lines > 3:
                        # Note won't fit - add page break marker
                        paginated_data.append("")
                        paginated_data.append("─" * 80)
                        paginated_data.append("[Note continues on next page]")
                        
                        # Fill to page boundary
                        while len(paginated_data) < self.lines_per_page:
                            paginated_data.append("")
                    
                    # Add the note block (without markers)
                    paginated_data.extend(note_block)
                    
                    # Skip to after MAINT_NOTE_END
                    i = j + 1
                    
                elif line not in ['MAINT_NOTE_START', 'MAINT_NOTE_END']:
                    # Regular line
                    paginated_data.append(line)
                    i += 1
                else:
                    i += 1
            
            current_page_data = paginated_data

        
        # Display lines with effects
        if typewriter_mode:
            # Typewriter effect for dynamic updates - faster for newly added content
            for line in current_page_data:
                self.add_output_line(line, delay=15)  # Faster typewriter for better UX
        elif line_by_line:
            # Line-by-line scrolling for new displays - consistent speed
            for line in current_page_data:
                self.add_output_line(line, delay=20)  # Faster line-by-line for consistency
        else:
            # Instant display for navigation/refresh
            for line in current_page_data:
                self.add_output_line(line, delay=0)
        
        self.output.config(state="disabled")
        
        # Set results status
        if total_pages > 1:
            self.status_controller.set_results(page + 1, total_pages, len(data_array))
        else:
            # For single page, still show results status but without pagination info
            self.status_controller.set_results(1, 1, len(data_array))

    def add_output_line(self, text, delay=0):
        """Add line to output with proper formatting for titles, watched seasons, and note IDs."""
        self.output.config(state="normal")
        
        

        
        # Check for season status markers (PHASE 6: Episode display)
        if text.strip().startswith("SEASON_"):
            marker_end = text.find(":")
            if marker_end > 0:
                marker = text[:marker_end].strip()
                line_text = text[marker_end + 1:].strip()
                
                # Apply appropriate tag based on marker
                if marker == "SEASON_COMPLETE":
                    self.output.insert("end", line_text + "\n", "season_complete")
                elif marker == "SEASON_NEW":
                    self.output.insert("end", line_text + "\n", "season_new")
                elif marker == "SEASON_INCOMPLETE":
                    self.output.insert("end", line_text + "\n", "season_incomplete")
                elif marker == "SEASON_SERVER":
                    self.output.insert("end", line_text + "\n", "normal")
                elif marker == "SEASON_UNAVAILABLE":
                    self.output.insert("end", line_text + "\n", "season_unavailable")
                else:
                    self.output.insert("end", text + "\n", "normal")
                
                self.output.config(state="disabled")
                if delay > 0:
                    self.root.update()
                    time.sleep(delay / 1000.0)
                return
        
        # Check for investigate marker (process first)
        if text.strip().startswith("INVESTIGATE_MARKER:"):
            clean_text = text.replace("INVESTIGATE_MARKER:", "", 1)
            # New format: [M] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix = match.group(1)  # [M] ID: tt123 
                title = match.group(2).strip()  # Title
                rest = match.group(3)  # | (year) | ...
                self.output.insert("end", prefix, "normal")
                self.output.insert("end", "🔍 ", "white_investigate")
                self.output.insert("end", title, "bold_title")
                self.output.insert("end", rest + "\n", "normal")
            else:
                # Fallback if regex fails
                self.output.insert("end", "🔍 ", "white_investigate")
                self.output.insert("end", clean_text + "\n", "normal")
        # Check for wishlist title marker (PLEX-aware)
        elif text.strip().startswith("WISHLIST_TITLE:"):
            # Strip WISHLIST_TITLE: marker and check for embedded PLEX_MARKER
            clean_text = text.replace("WISHLIST_TITLE:", "", 1).strip()
            
            # CRITICAL: If PLEX_MARKER exists, delegate to PLEX handler
            if "PLEX_MARKER:" in clean_text:
                # New format: PLEX_MARKER:ID: tt123 Title | (year) | ...
                after_plex = clean_text.split("PLEX_MARKER:")[1]
                
                # Extract ID and rest: ID: tt123 Title | (year) | ...
                if "ID:" in after_plex:
                    # Split to get ID number and the rest
                    id_and_rest = after_plex.split("ID:", 1)[1]  # tt123 Title | (year) | ...
                    parts = id_and_rest.split(" | ", 1)
                    
                    if len(parts) >= 2:
                        # parts[0] = "tt123 Title"
                        # parts[1] = "(year) | ..."
                        id_and_title = parts[0].strip().split(" ", 1)
                        content_id = id_and_title[0]  # tt123
                        title_text = id_and_title[1] if len(id_and_title) > 1 else ""  # Title
                        rest = " | " + parts[1]  # | (year) | ...
                        
                        # Display: Title (cyan) + PLEX (blue) + ID + rest
                        self.output.insert("end", title_text, "bold_title")
                        self.output.insert("end", " | ", "normal")
                        self.output.insert("end", "PLEX ", "blue_plex")
                        self.output.insert("end", "ID: " + content_id, "normal")
                        self.output.insert("end", rest + "\n", "normal")
                    else:
                        # Fallback if parsing fails
                        self.output.insert("end", after_plex + "\n", "normal")
                else:
                    # Fallback: just display normally
                    self.output.insert("end", after_plex + "\n", "normal")
            
            # No PLEX_MARKER - standard wishlist title formatting
            # New format: ID: tt123 Title | (year) | ...
            elif "ID:" in clean_text:
                # Extract ID and title
                id_and_rest = clean_text.split("ID:", 1)[1]  # tt123 Title | (year) | ...
                parts = id_and_rest.split(" | ", 1)
                
                if len(parts) >= 2:
                    # parts[0] = "tt123 Title"
                    # parts[1] = "(year) | ..."
                    id_and_title = parts[0].strip().split(" ", 1)
                    content_id = id_and_title[0]  # tt123
                    title_text = id_and_title[1] if len(id_and_title) > 1 else ""  # Title
                    
                    # Display: Title (cyan) + | ID: + content_id + rest
                    self.output.insert("end", title_text, "bold_title")
                    self.output.insert("end", " | ID: " + content_id + " | " + parts[1] + "\n", "normal")
                else:
                    # Fallback
                    self.output.insert("end", clean_text + "\n", "bold_title")
            else:
                # No ID separator - just make whole line cyan
                self.output.insert("end", clean_text + "\n", "bold_title")
        
        #         # Check for dislike marker (process before other checks)
        elif text.strip().startswith("DISLIKE_MARKER:"):
            clean_text = text.replace("DISLIKE_MARKER:", "", 1)
            # New format: [M] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix = match.group(1)  # [M] ID: tt123 
                title = match.group(2).strip()  # Title
                rest = match.group(3)  # | ...
                self.output.insert("end", prefix, "normal")
                self.output.insert("end", title, "bold_title")
                self.output.insert("end", " | ", "normal")
                self.output.insert("end", "DISLIKED", "red_dislike")
                self.output.insert("end", rest + "\n", "normal")
            else:
                self.output.insert("end", clean_text + "\n", "normal")
        # Check for plex marker (can be anywhere in line)
        elif "PLEX_MARKER:" in text:
            # New format: [M] PLEX_MARKER:ID: tt123 Title | (year) | ...
            before_marker = text.split("PLEX_MARKER:")[0]
            after_marker = text.split("PLEX_MARKER:")[1]
            
            # Check for nested watched prefixes
            watched_prefix = None
            title_tag = "bold_title"  # Default
            
            if before_marker.startswith("MOVIE_WATCHED:"):
                before_marker = before_marker.replace("MOVIE_WATCHED:", "", 1)
                watched_prefix = "MOVIE_WATCHED"
                title_tag = "strikethrough_title"  # Watched movie = completed = grey strikethrough
            elif before_marker.startswith("SERIES_WATCHING:"):
                before_marker = before_marker.replace("SERIES_WATCHING:", "", 1)
                watched_prefix = "SERIES_WATCHING"
                title_tag = "watched_cyan"
            elif before_marker.startswith("SERIES_COMPLETE:"):
                before_marker = before_marker.replace("SERIES_COMPLETE:", "", 1)
                watched_prefix = "SERIES_COMPLETE"
                title_tag = "strikethrough_title"
            
            # Extract ID, title, and rest from after_marker
            # Format: ID: tt123 Title | (year) | ...
            if "ID:" in after_marker:
                id_and_rest = after_marker.split("ID:", 1)[1]  # tt123 Title | (year) | ...
                parts = id_and_rest.split(" | ", 1)
                
                if len(parts) >= 2:
                    # parts[0] = "tt123 Title"
                    # parts[1] = "(year) | ..."
                    id_and_title = parts[0].strip().split(" ", 1)
                    content_id = id_and_title[0]  # tt123
                    title = id_and_title[1] if len(id_and_title) > 1 else ""  # Title
                    rest = " | " + parts[1]  # | (year) | ...
                    
                    # Display: type indicator + title (colored) + PLEX + ID + rest
                    if before_marker and (before_marker.startswith("[M]") or before_marker.startswith("[S]")):
                        self.output.insert("end", before_marker.strip() + " ", "normal")
                        self.output.insert("end", title, title_tag)
                        self.output.insert("end", " | ", "normal")
                        self.output.insert("end", "PLEX ", "blue_plex")
                        self.output.insert("end", "ID: " + content_id, "normal")
                        self.output.insert("end", rest + "\n", "normal")
                    else:
                        # Fallback if no type indicator
                        self.output.insert("end", title, title_tag)
                        self.output.insert("end", " | ", "normal")
                        self.output.insert("end", "PLEX ", "blue_plex")
                        self.output.insert("end", "ID: " + content_id, "normal")
                        self.output.insert("end", rest + "\n", "normal")
                else:
                    # Fallback if parsing fails
                    self.output.insert("end", before_marker, "normal")
                    self.output.insert("end", "PLEX ", "blue_plex")
                    self.output.insert("end", after_marker + "\n", "normal")
            else:
                self.output.insert("end", text + "\n", "normal")
        # Check for watched movies (grey with strikethrough - completed)
        elif text.strip().startswith("MOVIE_WATCHED:"):
            # Remove prefix and format with strikethrough
            clean_text = text.replace("MOVIE_WATCHED:", "", 1)
            # New format: [M] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix_part = match.group(1)  # [M] ID: tt123 
                title_text = match.group(2).strip()  # Title
                rest_parts = match.group(3)  # | ...
                
                self.output.insert("end", prefix_part, "normal")
                self.output.insert("end", title_text, "strikethrough_title")
                self.output.insert("end", rest_parts + "\n", "normal")
            else:
                self.output.insert("end", clean_text + "\n", "strikethrough_title")
        elif text.strip().startswith("DISLIKED:"):
            clean_text = text.replace("DISLIKED:", "", 1)
            # New format: [M] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix_part = match.group(1)  # [M] ID: tt123 
                title_text = match.group(2).strip()  # Title
                rest_parts = match.group(3)  # | ...
                self.output.insert("end", prefix_part, "normal")
                self.output.insert("end", title_text, "red_dislike")
                self.output.insert("end", rest_parts + "\n", "normal")
            else:
                self.output.insert("end", clean_text + "\n", "red_dislike")

        # Check for partially watched series (cyan title, no strikethrough)
        elif text.strip().startswith("SERIES_WATCHING:"):
            # Remove prefix and format with cyan
            clean_text = text.replace("SERIES_WATCHING:", "", 1)
            # New format: [S] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix_part = match.group(1)  # [S] ID: tt123 
                title_text = match.group(2).strip()  # Title
                rest_parts = match.group(3)  # | ...
                
                self.output.insert("end", prefix_part, "normal")
                self.output.insert("end", title_text, "watched_cyan")
                self.output.insert("end", rest_parts + "\n", "normal")
            else:
                # Fallback if parsing fails
                self.output.insert("end", clean_text + "\n", "watched_cyan")
        # Check for fully watched series (strikethrough title)
        elif text.strip().startswith("SERIES_COMPLETE:"):
            # Remove prefix and format with strikethrough
            clean_text = text.replace("SERIES_COMPLETE:", "", 1)
            # New format: [S] ID: tt123 Title | ...
            match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', clean_text)
            if match:
                prefix_part = match.group(1)  # [S] ID: tt123 
                title_text = match.group(2).strip()  # Title
                rest_parts = match.group(3)  # | ...
                
                self.output.insert("end", prefix_part, "normal")
                self.output.insert("end", title_text, "strikethrough_title")
                self.output.insert("end", rest_parts + "\n", "normal")
            else:
                # Fallback if parsing fails
                self.output.insert("end", clean_text + "\n", "strikethrough_title")
        # Check for maintenance note title+ID (combined line)
        elif text.strip().startswith("MAINT_TITLE_COMPLETE:"):
            # Completed note with strikethrough
            parts = text.strip().replace("MAINT_TITLE_COMPLETE:", "").split("|ID:")
            title_text = parts[0].strip()
            rest = parts[1] if len(parts) > 1 else ""
            id_modified = rest.split("|MODIFIED:")
            id_text = id_modified[0].strip()
            modified_text = id_modified[1].strip() if len(id_modified) > 1 else ""
            
            self.output.insert("end", "  ", "normal")
            self.output.insert("end", title_text, "strikethrough_title")
            self.output.insert("end", " | ID: ", "normal")
            self.output.insert("end", id_text, "bold_note_id")
            self.output.insert("end", " | Modified: ", "normal")
            self.output.insert("end", modified_text + "\n", "normal")
        elif text.strip().startswith("MAINT_TITLE:"):
            # Active note with yellow formatting
            parts = text.strip().replace("MAINT_TITLE:", "").split("|ID:")
            title_text = parts[0].strip()
            rest = parts[1] if len(parts) > 1 else ""
            id_modified = rest.split("|MODIFIED:")
            id_text = id_modified[0].strip()
            modified_text = id_modified[1].strip() if len(id_modified) > 1 else ""
            
            self.output.insert("end", "  ", "normal")
            self.output.insert("end", title_text, "bold_maint_title")
            self.output.insert("end", " | ID: ", "normal")
            self.output.insert("end", id_text, "bold_note_id")
            self.output.insert("end", " | Modified: ", "normal")
            self.output.insert("end", modified_text + "\n", "normal")
        # Check if line is a maintenance note title/ID line (format: TITLE:...|ID:...|MODIFIED:...)
        elif text.strip().startswith("TITLE:") and "ID:" in text and "MODIFIED:" in text:
            try:
                # Parse the three parts
                parts = text.split("|")
                title_part = parts[0].replace("TITLE:", "").strip()
                id_part = parts[1].replace("ID:", "").strip()
                modified_part = parts[2].replace("MODIFIED:", "").strip()
                
                # Format: Title (bold yellow) | ID: N (bold yellow) | Modified: date (green)
                self.output.insert("end", f"  {title_part}", "bold_maint_title")
                self.output.insert("end", " | ID: ", "normal")
                self.output.insert("end", id_part, "bold_note_id")
                self.output.insert("end", " | Modified: ", "normal")
                self.output.insert("end", modified_part + "\n", "green_text")
            except Exception:
                # Fallback to normal if parsing fails
                self.output.insert("end", text + "\n", "normal")
        # Check if line is a maintenance note ID line (old format fallback)
        elif text.strip().startswith("ID: ") and "|" in text:
            # Bold the entire ID line in yellow
            self.output.insert("end", text + "\n", "bold_note_id")
        # Check if line is a separator line (all dashes or equals)
        elif text.strip() and all(c in ['-', '=', ' '] for c in text.strip()):
            # Display separator lines as-is
            self.output.insert("end", text + "\n", "normal")
        # Check if line contains watched seasons info
        elif "Watched: Seasons" in text or "-> Watched:" in text:
            # Find the watched info and make it bold
            try:
                if "Watched: Seasons" in text:
                    before_watched = text.split("Watched: Seasons")[0]
                    watched_part = "Watched: Seasons" + text.split("Watched: Seasons")[1]
                    self.output.insert("end", before_watched, "normal")
                    self.output.insert("end", watched_part + "\n", "bold_watched")
                else:
                    before_watched = text.split("-> Watched:")[0]
                    watched_part = "-> Watched:" + text.split("-> Watched:")[1]
                    self.output.insert("end", before_watched, "normal")
                    self.output.insert("end", watched_part + "\n", "bold_watched")
            except Exception:
                # Fallback if parsing fails
                self.output.insert("end", text + "\n", "normal")
        # Check if line contains movie/series title (starts with [M] or [S])
        elif text.startswith(("[M]", "[S]")):
            # Parse title from new format: "[M] ID: tt123 Title | (Year) | ..."
            try:
                # Check if this is watched content by looking for watched* indicator
                is_watched = "watched*" in text
                
                # New format: [M] ID: tt123 Title | ...
                # Extract using regex
                match = re.match(r'(\[.\]\s+ID:\s+\w+\s+)(.+?)(\s+\|.*)$', text)
                if match:
                    prefix = match.group(1)  # [M] ID: tt123 
                    title_text = match.group(2).strip()  # Title
                    rest = match.group(3)  # | ...
                    
                    # Insert with cyan formatting for title
                    self.output.insert("end", prefix, "normal")
                    self.output.insert("end", title_text, "bold_title")
                    self.output.insert("end", rest + "\n", "normal")
                else:
                    # Fallback: Apply cyan to titles even if detailed parsing failed
                    if text.startswith(("[M]", "[S]")):
                        # Title line - try to extract title portion
                        if " | " in text:
                            # Find first pipe and make everything before it cyan
                            parts = text.split(" | ", 1)
                            self.output.insert("end", parts[0], "bold_title")
                            self.output.insert("end", " | " + parts[1] + "\n", "normal")
                        else:
                            # No pipe found - make whole line cyan
                            self.output.insert("end", text + "\n", "bold_title")
                    else:
                        # Not a title line - use normal green
                        self.output.insert("end", text + "\n", "normal")
            except Exception:
                # Fallback to normal insertion if any error occurs
                self.output.insert("end", text + "\n", "normal")
        else:
            # Regular line - use normal formatting
            self.output.insert("end", text + "\n", "normal")
        
        self.output.config(state="disabled")
        
        if delay > 0:
            self.root.update()
            time.sleep(delay / 1000.0)

    def next_page(self):
        """Go to next page with consistent scrolling."""
        if hasattr(self, 'output_lines') and self.output_lines:
            total_pages = (len(self.output_lines) + self.lines_per_page - 1) // self.lines_per_page
            if self.current_page < total_pages - 1:
                self.print_data(self.output_lines, self.current_page + 1, line_by_line=True)

    def prev_page(self):
        """Go to previous page with consistent scrolling."""
        if self.current_page > 0:
            self.print_data(self.output_lines, self.current_page - 1, line_by_line=True)

    def goto_page(self, page_num):
        """Go to specific page with consistent scrolling."""
        if hasattr(self, 'output_lines') and self.output_lines:
            total_pages = (len(self.output_lines) + self.lines_per_page - 1) // self.lines_per_page
            if 1 <= page_num <= total_pages:
                self.print_data(self.output_lines, page_num - 1, line_by_line=True)

    def add_output(self, text: str):
        """Add text to output buffer."""
        self.output_lines.append(text)

    def save_to_buffer(self, command: str):
        """Save command to buffer for re-execution."""
        try:
            # Only save list-generating commands to buffer
            list_commands = [
                'top10', 'best', 'new', 'random', 'stats',
                'print/', 'healthcheck'
            ]
            
            if any(command.startswith(cmd) for cmd in list_commands):
                self.buffer_command = command
                logging.debug(f"Saved command to buffer: {command}")
            else:
                logging.debug(f"Not saving non-list command: {command}")
        except Exception as e:
            logging.error(f"Error saving to buffer: {e}")
    
    def recall_buffer(self):
        """Recall previous list by re-executing buffer command for fresh data."""
        try:
            if not self.buffer_command:
                self.add_output("No previous list in buffer")
                self.print_data(self.output_lines, force_page_1=True)
                return
            
            # Re-execute the command to get fresh data with current watched status
            logging.info(f"Recalling buffer: re-executing '{self.buffer_command}'")
            
            # Execute the buffer command directly without showing in input
            self.start_database_worker(self.buffer_command)
            
            # Ensure input field is clear
            self.input.delete(0, tk.END)
            
        except Exception as e:
            logging.error(f"Error recalling buffer: {e}")
            self.add_output(f"Error recalling previous list: {str(e)}")

    def clear_output(self):
        """Clear output buffer and display."""
        self.output_lines = []
        self.output.config(state="normal")
        self.output.delete(1.0, tk.END)
        self.output.config(state="disabled")
        self.current_page = 0

    def start_database_worker(self, command: str):
        """Start database worker in separate thread."""
        try:
            if self.worker_thread and self.worker_thread.is_alive():
                self.add_output("Previous command still running, please wait...")
                return

            if not self.db_path or not os.path.exists(self.db_path):
                self.add_output("Database not found. Please ensure the database is built.")
                return

            # Clear queues
            while not self.progress_queue.empty():
                try:
                    self.progress_queue.get_nowait()
                except queue.Empty:
                    break

            while not self.result_queue.empty():
                try:
                    self.result_queue.get_nowait()
                except queue.Empty:
                    break

            # Set lock state
            self.status_controller.set_lock(command)

            # Create worker and start thread
            # Pass caches to worker so they persist between commands
            self.db_worker = DatabaseWorker(
                self.db_path, 
                self.progress_queue, 
                self.result_queue, 
                self.last_search_base, 
                self.last_scan_filter, 
                self.season_comparison_cache,
                gui_reference=self
            )
            self.worker_thread = threading.Thread(target=self.db_worker.execute_command, args=(command,), daemon=True)
            self.worker_thread.start()

        except Exception as e:
            logging.error(f"Worker start error: {e}")
            self.add_output(f"Error starting database worker: {str(e)}")
            self.status_controller.set_ready()

    def check_worker_results(self):
        """Check for worker thread results and progress updates."""
        try:
            # Check for progress updates
            try:
                while True:
                    progress_type, progress_data = self.progress_queue.get_nowait()
                    if progress_type == "progress":
                        self.status_controller.update_progress(progress_data)
            except queue.Empty:
                pass

            # Check for command results
            try:
                result_data = self.result_queue.get_nowait()
                result_type = result_data[0]
                results = result_data[1]
                filters = result_data[2]
                last_search_base = result_data[3] if len(result_data) > 3 else None
                last_scan_filter = result_data[4] if len(result_data) > 4 else None
                
                # Process results
                if result_type == "success":
                    # Update GUI's persistent filter if worker returned one
                    if last_scan_filter is not None:
                        self.last_scan_filter = last_scan_filter
                    self.handle_command_results(results, filters, last_search_base)
                elif result_type == "error":
                    # Database connection errors - preserve display
                    if hasattr(self, 'error_lines') and self.error_lines:
                        for _ in range(len(self.error_lines)):
                            if self.output_lines:
                                self.output_lines.pop()
                        self.error_lines = []
                    
                    self.error_lines = results
                    for line in results:
                        self.add_output(line)
                    
                    self.print_data(self.output_lines, page=self.current_page, line_by_line=False)
                    self.status_controller.set_ready()
                
            except queue.Empty:
                pass

        except Exception as e:
            logging.error(f"Worker results check error: {e}")

        # Schedule next check
        self.root.after(100, self.check_worker_results)
    
    def _open_plex_folder_picker(self):
        """Open folder picker for Plex configuration."""
        try:
            from tkinter import filedialog
            
            # Open folder dialog
            folder_path = filedialog.askdirectory(
                title="Select Plex Media Folder",
                mustexist=True
            )
            
            if folder_path:
                # Save the folder via worker thread
                if self.worker_thread and self.worker_thread.is_alive():
                    self.add_output("Please wait for current operation to complete")
                    self.print_data(self.output_lines, force_page_1=True)
                    return
                
                # Create a worker to save the folder
                def save_folder():
                    try:
                        db_worker = DatabaseWorker(self.db_path, self.progress_queue, self.result_queue, self.last_search_base, self.season_comparison_cache)
                        if db_worker.connect():
                            results = db_worker._save_plex_folder(folder_path, "media")
                            self.result_queue.put(("success", results, [], None))
                        else:
                            self.result_queue.put(("error", ["Failed to connect to database"], []))
                    except Exception as e:
                        logging.error(f"Error saving Plex folder: {e}")
                        self.result_queue.put(("error", [f"Error: {str(e)}"], []))
                
                self.status_controller.set_lock("config/plex")
                self.worker_thread = threading.Thread(target=save_folder, daemon=True)
                self.worker_thread.start()
            else:
                self.add_output("Folder selection cancelled")
                self.print_data(self.output_lines, force_page_1=True)
                self.status_controller.set_ready()
                
        except Exception as e:
            logging.error(f"Error opening folder picker: {e}")
            self.add_output(f"Error: {str(e)}")
            self.print_data(self.output_lines, force_page_1=True)
            self.status_controller.set_ready()

    def _build_plex_season_cache(self) -> int:
        """
        Build cache of episodes per season for each series on Plex server.
        
        NEW: Tracks individual episodes, not just season numbers.
        Detects incomplete seasons and missing episodes.
        
        Returns:
            int: Number of series found in cache
        """
        try:
            self.plex_season_cache = {}
            
            # Get Plex folder paths from database
            plex_paths = []
            try:
                if self.db_path and os.path.exists(self.db_path):
                    conn = sqlite3.connect(self.db_path, timeout=5)
                    cursor = conn.cursor()
                    cursor.execute("SELECT folder_path FROM plex_config")
                    plex_paths = [row[0] for row in cursor.fetchall() if row[0]]
                    conn.close()
            except Exception as e:
                logging.warning(f"Could not read Plex config: {e}")
                return 0
            
            if not plex_paths:
                logging.info("No Plex folders configured")
                return 0
            
            # Scan each Plex folder
            for folder_path in plex_paths:
                if not os.path.exists(folder_path):
                    logging.warning(f"Plex folder not found: {folder_path}")
                    continue
                
                # Get all video files
                video_files = self._scan_folder_for_videos_helper(folder_path)
                
                # Process each file
                for filepath in video_files:
                    filename = os.path.basename(filepath)
                    
                    # Extract series info (now includes episode number)
                    series_info = self._parse_series_filename(filename)
                    if series_info and series_info.get("season_number"):
                        title = series_info["title"]
                        season = series_info["season_number"]
                        episode = series_info.get("episode_number", 0)
                        
                        # Initialize series if not exists
                        if title not in self.plex_season_cache:
                            self.plex_season_cache[title] = {}
                        
                        # Initialize season if not exists
                        if season not in self.plex_season_cache[title]:
                            self.plex_season_cache[title][season] = []
                        
                        # Add episode to list (avoid duplicates)
                        if episode > 0 and episode not in self.plex_season_cache[title][season]:
                            self.plex_season_cache[title][season].append(episode)
            
            # Sort episode lists for each season
            for series in self.plex_season_cache:
                for season in self.plex_season_cache[series]:
                    self.plex_season_cache[series][season].sort()
            
            logging.info(f"Plex season cache built: {len(self.plex_season_cache)} series")
            return len(self.plex_season_cache)
            
        except Exception as e:
            logging.error(f"Error building Plex season cache: {e}")
            return 0
    
    
    def _scan_folder_for_videos_helper(self, folder_path: str) -> list:
        """
        Scan folder for video files (helper for season cache building).
        Only scans 2 levels deep to match DatabaseWorker behavior.
        
        Returns:
            list: List of video file paths
        """
        video_extensions = {".mkv", ".mp4", ".avi", ".m4v", ".mov", 
                          ".wmv", ".flv", ".webm", ".mpg", ".mpeg"}
        video_files = []
        
        try:
            for root, dirs, files in os.walk(folder_path):
                # Filter out hidden/system directories
                dirs[:] = [d for d in dirs if not d.startswith(".") and 
                          not d.startswith("$") and 
                          d.lower() not in ["system volume information", 
                                           "$recycle.bin", "recycler"]]
                
                # Limit depth to 2 levels
                depth = root[len(folder_path):].count(os.sep)
                if depth > 1:
                    dirs[:] = []
                
                for file in files:
                    # Skip hidden/system files
                    if file.startswith(".") or file.startswith("$"):
                        continue
                    
                    ext = os.path.splitext(file.lower())[1]
                    if ext in video_extensions:
                        video_files.append(os.path.join(root, file))
        except Exception as e:
            logging.error(f"Error scanning folder for videos: {e}")
        
        return video_files
    
    
    def _parse_series_filename(self, filename: str) -> dict:
        """
        Parse season AND episode numbers from series filename.
        
        Handles patterns:
        - S01E01, s01e01, S1E1
        - Season 1, season 01
        - Series.S01.E01
        
        Args:
            filename: Video filename to parse
            
        Returns:
            dict: {"title": str, "season_number": int, "episode_number": int} or None
        """
        try:
            # Remove extension
            name = os.path.splitext(filename)[0]
            
            # Pattern 1: S01E01, s01e01, S1E1
            match = re.search(r"[Ss](\d{1,2})[Ee](\d{1,2})", name)
            if match:
                season_num = int(match.group(1))
                episode_num = int(match.group(2))
                # Extract title (everything before season indicator)
                title = name[:match.start()].strip()
                # Clean title
                title = re.sub(r"[._]", " ", title).strip()
                return {
                    "title": title,
                    "season_number": season_num,
                    "episode_number": episode_num
                }
            
            # Pattern 2: Season 1 Episode 5 (less common but supported)
            match = re.search(r"[Ss]eason\s+(\d{1,2}).*?[Ee]pisode\s+(\d{1,2})", name, re.IGNORECASE)
            if match:
                season_num = int(match.group(1))
                episode_num = int(match.group(2))
                title = name[:match.start()].strip()
                title = re.sub(r"[._]", " ", title).strip()
                return {
                    "title": title,
                    "season_number": season_num,
                    "episode_number": episode_num
                }
            
            # Not a series file (no season/episode indicator found)
            return None
            
        except Exception as e:
            logging.error(f"Error parsing series filename '{filename}': {e}")
            return None
    

    def _build_tmdb_season_cache(self) -> int:
        """
        Build cache of total season counts from TMDB API.
        
        For each series in Plex cache, queries TMDB API to get current season count.
        Respects TMDB rate limits (40 requests/second).
        
        Returns:
            int: Number of series successfully queried from TMDB
        """
        try:
            if not hasattr(self, 'plex_season_cache') or not self.plex_season_cache:
                logging.warning("Plex season cache not built - skipping TMDB cache")
                return 0
            
            self.tmdb_season_cache = {}
            
            # Get content IDs for series in Plex cache
            series_titles = list(self.plex_season_cache.keys())
            
            if not series_titles:
                logging.info("No series in Plex cache to query TMDB")
                return 0
            
            # Query database for content IDs matching these titles
            try:
                conn = sqlite3.connect(self.db_path, timeout=5)
                cursor = conn.cursor()
                
                # Use parameterized query with IN clause
                placeholders = ','.join('?' * len(series_titles))
                query = f"""
                    SELECT content_id, title FROM content 
                    WHERE LOWER(title) IN ({placeholders}) 
                    AND type IN ('series', 'miniseries', 'short_series')
                """
                
                # Convert titles to lowercase for case-insensitive matching
                lowercase_titles = [t.lower() for t in series_titles]
                cursor.execute(query, lowercase_titles)
                
                series_mapping = {}  # {lowercase_title: content_id}
                for content_id, title in cursor.fetchall():
                    series_mapping[title.lower()] = content_id
                
                conn.close()
                
                logging.info(f"Found {len(series_mapping)} series IDs in database")
                
            except Exception as e:
                logging.error(f"Database lookup for series IDs failed: {e}")
                return 0
            
            # Query TMDB API for each series (with rate limiting)
            success_count = 0
            total = len(series_mapping)
            
            # Create temporary worker for TMDB queries
            db_worker = DatabaseWorker(
                self.db_path, 
                self.progress_queue, 
                self.result_queue,
                self.last_search_base,
                self.last_scan_filter
            , self.season_comparison_cache)
            
            if not db_worker.connect():
                logging.error("Failed to connect to database for TMDB queries")
                return 0
            
            for i, (title_lower, content_id) in enumerate(series_mapping.items(), 1):
                # Find original title (preserve case)
                original_title = None
                for t in series_titles:
                    if t.lower() == title_lower:
                        original_title = t
                        break
                
                if not original_title:
                    continue
                
                # Update progress
                self.status_controller.update_progress(
                    f"Querying TMDB: {i}/{total} series"
                )
                self.root.update()
                
                # Query TMDB
                season_count = db_worker._get_tmdb_season_count(content_id)
                
                if season_count is not None:
                    self.tmdb_season_cache[original_title] = season_count
                    success_count += 1
                    logging.debug(f"TMDB: {original_title} = {season_count} seasons")
                
                # Rate limiting: TMDB allows 40 requests/second
                # Sleep 30ms between requests = ~33 requests/second (safe)
                if i < total:
                    time_module.sleep(0.03)
            
            logging.info(f"TMDB season cache built: {success_count}/{total} series")
            return success_count
            
        except Exception as e:
            logging.error(f"Error building TMDB season cache: {e}")
            return 0


    def _compare_season_availability(self) -> int:
        """
        Compare Plex seasons vs TMDB seasons, identify missing seasons.
        
        Merges plex_season_cache and tmdb_season_cache to detect:
        - Series on Plex with available new seasons on TMDB
        - Series on Plex but not in database (can't compare)
        - Series in database but not on Plex (informational)
        
        Returns:
            int: Number of series with missing seasons
        """
        try:
            if not hasattr(self, 'plex_season_cache') or not self.plex_season_cache:
                logging.warning("Plex season cache not built - skipping comparison")
                return 0
            
            if not hasattr(self, 'tmdb_season_cache') or not self.tmdb_season_cache:
                logging.warning("TMDB season cache not built - skipping comparison")
                return 0
            
            self.season_comparison_cache = {}
            missing_count = 0
            
            # Compare each series in Plex cache
            for series_title, plex_seasons in self.plex_season_cache.items():
                # Check if we have TMDB data for this series
                if series_title in self.tmdb_season_cache:
                    tmdb_seasons = self.tmdb_season_cache[series_title]
                    
                    # Get max season from Plex (handle new dict structure)
                    if isinstance(plex_seasons, dict):
                        # New structure: {season_num: [episodes]}
                        max_plex_season = max(plex_seasons.keys()) if plex_seasons else 0
                    else:
                        # Old structure: just an int
                        max_plex_season = plex_seasons
                    
                    # Detect missing seasons
                    missing_seasons = []
                    if tmdb_seasons > max_plex_season:
                        # Generate list of missing season numbers
                        missing_seasons = list(range(max_plex_season + 1, tmdb_seasons + 1))
                        missing_count += 1
                        logging.info(f"Missing seasons for {series_title}: {missing_seasons}")
                    
                    # Store comparison result
                    self.season_comparison_cache[series_title] = {
                        'on_server': max_plex_season,
                        'available': tmdb_seasons,
                        'missing': missing_seasons
                    }
                else:
                    # Series on Plex but no TMDB data (not in database or no TMDB ID)
                    logging.debug(f"No TMDB data for series on Plex: {series_title}")
                    # Get max season from Plex (handle dict structure)
                    if isinstance(plex_seasons, dict):
                        max_plex_season = max(plex_seasons.keys()) if plex_seasons else 0
                    else:
                        max_plex_season = plex_seasons
                    self.season_comparison_cache[series_title] = {
                        'on_server': max_plex_season,
                        'available': None,
                        'missing': []
                    }
            
            # Log series in TMDB cache but not on Plex (informational only)
            for series_title, tmdb_seasons in self.tmdb_season_cache.items():
                if series_title not in self.plex_season_cache:
                    logging.debug(f"Series in database but not on Plex: {series_title} ({tmdb_seasons} seasons available)")
            
            logging.info(f"Season comparison complete: {missing_count} series with missing seasons")
            return missing_count
            
        except Exception as e:
            logging.error(f"Error comparing season availability: {e}")
            return 0


    def toggle_blink_visibility(self):
        """
        Toggle visibility of blinking text (500ms intervals).
        
        PHASE 5: Blinking effect for missing season numbers.
        Toggles foreground color between yellow and background color.
        """
        try:
            if not hasattr(self, 'blink_visible'):
                self.blink_visible = True
            
            # Toggle state
            self.blink_visible = not self.blink_visible
            
            # Update tag appearance
            if self.blink_visible:
                # Show: yellow text
                self.output.tag_configure("blink_text", foreground="#FFFF00")
            else:
                # Hide: same as background (black)
                self.output.tag_configure("blink_text", foreground="#000000")
            
            # Schedule next toggle
            self.root.after(500, self.toggle_blink_visibility)
            
        except Exception as e:
            logging.error(f"Blink toggle error: {e}")

    def quit_application(self):
        """Quit the application safely."""
        try:
            if self.worker_thread and self.worker_thread.is_alive():
                if self.db_worker:
                    self.db_worker.stop()
                self.worker_thread.join(timeout=2.0)
            
            logging.info("Application shutting down")
            self.root.quit()
            self.root.destroy()
            
        except Exception as e:
            logging.error(f"Shutdown error: {e}")
            self.root.destroy()


def main():
    """Main application entry point."""
    try:
        # Create root window
        root = tk.Tk()
        root.title("Movie Database Terminal")
        
        # Hide window initially
        root.withdraw()
        
        # Create GUI
        app = TerminalGUI(root)
        
        # Show window after initialization
        root.deiconify()
        
        # Set focus to input field
        app.input.focus_set()
        
        # Start main loop
        root.mainloop()
        
    except Exception as e:
        logging.error(f"Main application error: {e}")
        print(f"Application error: {e}")


if __name__ == "__main__":
    main()