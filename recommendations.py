#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TMDB Recommendations Script v1.3
Queries TMDB API for similar content based on search filters
Returns formatted results matching GUI display style

Usage:
    python recommendations.py "similar/t*breaking bad/series"
    python recommendations.py "a*kate mulgrew"
    python recommendations.py "a*mulgrew*"
    python recommendations.py "t*justified"
    python recommendations.py "t*justified*"
"""

import sys
import io
import os
import requests
import json
from typing import List, Dict, Any, Optional

# Force UTF-8 encoding for stdout/stderr on Windows
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# TMDB API Configuration
TMDB_API_KEY = "8246ff0894371c847cc315c3e4369eeb"
TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"


def parse_filters(filter_string: str) -> Dict[str, str]:
    """
    Parse filter string into dictionary.
    
    Examples:
        "t*breaking bad/series" -> {'t': 'breaking bad', 'type': 'series'}
        "t*inception/movies/y*2010" -> {'t': 'inception', 'type': 'movie', 'y': '2010'}
    """
    filters = {}
    parts = filter_string.split('/')
    
    for part in parts:
        part = part.strip()
        if '*' in part:
            filter_code, search_term = part.split('*', 1)
            if filter_code.strip() and search_term.strip():
                filters[filter_code.strip()] = search_term.strip()
        elif part in ['series', 'movie', 'movies']:
            filters['type'] = 'tv' if part == 'series' else 'movie'
    
    return filters


def search_tmdb_content(title: str, content_type: str = None, year: str = None) -> Optional[Dict[str, Any]]:
    """
    Search TMDB for content by title.
    
    Args:
        title: Content title to search for
        content_type: 'movie' or 'tv' (None for both)
        year: Year or year range (e.g., '2008' or '2008-2013')
    
    Returns:
        Best matching content item or None
    """
    try:
        # Extract single year from range if provided
        search_year = None
        if year:
            if '-' in year:
                search_year = year.split('-')[0]  # Use start year
            else:
                search_year = year
        
        # Search based on type
        if content_type == 'tv':
            endpoint = f"{TMDB_BASE_URL}/search/tv"
        elif content_type == 'movie':
            endpoint = f"{TMDB_BASE_URL}/search/movie"
        else:
            # Try TV first, then movie
            result = search_tmdb_content(title, 'tv', year)
            if result:
                return result
            return search_tmdb_content(title, 'movie', year)
        
        params = {
            'api_key': TMDB_API_KEY,
            'query': title,
            'include_adult': False
        }
        
        if search_year:
            if content_type == 'tv':
                params['first_air_date_year'] = search_year
            else:
                params['year'] = search_year
        
        response = requests.get(endpoint, params=params, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        results = data.get('results', [])
        
        if not results:
            return None
        
        # Return first result (most relevant)
        return results[0]
        
    except Exception as e:
        print(f"Error searching TMDB: {e}", file=sys.stderr)
        return None


def get_similar_content(tmdb_id: int, content_type: str) -> List[Dict[str, Any]]:
    """
    Get similar content from TMDB.
    
    Args:
        tmdb_id: TMDB content ID
        content_type: 'movie' or 'tv'
    
    Returns:
        List of similar content items
    """
    try:
        # Try similar endpoint first
        endpoint = f"{TMDB_BASE_URL}/{content_type}/{tmdb_id}/similar"
        
        params = {
            'api_key': TMDB_API_KEY,
            'language': 'en-US',
            'page': 1
        }
        
        response = requests.get(endpoint, params=params, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        results = data.get('results', [])
        
        # If no similar results, try recommendations
        if not results:
            endpoint = f"{TMDB_BASE_URL}/{content_type}/{tmdb_id}/recommendations"
            response = requests.get(endpoint, params=params, timeout=10)
            response.raise_for_status()
            data = response.json()
            results = data.get('results', [])
        
        return results[:20]  # Limit to top 20
        
    except Exception as e:
        print(f"Error getting similar content: {e}", file=sys.stderr)
        return []


def get_rating_stars(rating: float) -> str:
    """Generate star rating symbols based on numeric rating (0-10 scale)."""
    if rating >= 9.0:
        return "***"
    elif rating >= 7.0:
        return "**-"
    else:
        return "*--"


def format_genres(genre_ids: List[int], content_type: str) -> str:
    """Convert genre IDs to genre names."""
    # TMDB genre mappings
    movie_genres = {
        28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
        99: "Documentary", 18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History",
        27: "Horror", 10402: "Music", 9648: "Mystery", 10749: "Romance", 878: "Sci-Fi",
        10770: "TV Movie", 53: "Thriller", 10752: "War", 37: "Western"
    }
    
    tv_genres = {
        10759: "Action & Adventure", 16: "Animation", 35: "Comedy", 80: "Crime",
        99: "Documentary", 18: "Drama", 10751: "Family", 10762: "Kids",
        9648: "Mystery", 10763: "News", 10764: "Reality", 10765: "Sci-Fi & Fantasy",
        10766: "Soap", 10767: "Talk", 10768: "War & Politics", 37: "Western"
    }
    
    genre_map = tv_genres if content_type == 'tv' else movie_genres
    
    genre_names = [genre_map.get(gid, "Unknown") for gid in genre_ids[:3]]  # Max 3 genres
    return ", ".join(genre_names) if genre_names else "Unknown"


def format_result(item: Dict[str, Any], content_type: str) -> str:
    """
    Format TMDB result to match GUI display style.
    
    Format:
        [M] *** Title (Year) | Movie | Genre1, Genre2 | 120min | 8.5/10 | 50,000 votes
        [S] **- Title (Year-Year) | Series | Genre1, Genre2 | 5 seasons | 8.0/10 | 30,000 votes
    """
    try:
        # Type indicator
        type_indicator = "[M]" if content_type == 'movie' else "[S]"
        
        # Title
        title = item.get('title') if content_type == 'movie' else item.get('name', 'Unknown')
        
        # Rating and stars
        rating = item.get('vote_average', 0)
        stars = get_rating_stars(rating)
        
        # Year
        if content_type == 'movie':
            release_date = item.get('release_date', '')
            year = release_date[:4] if release_date else 'Unknown'
        else:
            first_air = item.get('first_air_date', '')
            year = first_air[:4] if first_air else 'Unknown'
        
        # Genres
        genre_ids = item.get('genre_ids', [])
        genres = format_genres(genre_ids, content_type)
        
        # Rating and votes
        rating_str = f"{rating:.1f}/10" if rating > 0 else "N/A"
        votes = item.get('vote_count', 0)
        votes_str = f"{votes:,}" if votes > 0 else "0"
        
        # Build format string based on type
        if content_type == 'movie':
            # For movies: include runtime (not available from search, use placeholder)
            return f"{type_indicator} {stars} {title} ({year}) | Movie | {genres} | N/A | {rating_str} | {votes_str} votes"
        else:
            # For series: include season count if available
            return f"{type_indicator} {stars} {title} ({year}) | Series | {genres} | N/A | {rating_str} | {votes_str} votes"
        
    except Exception as e:
        return f"Error formatting result: {e}"


def main():
    """Main entry point with enhanced command routing."""
    if len(sys.argv) < 2:
        print("Usage: python recommendations.py 'command'", file=sys.stderr)
        print("Examples:", file=sys.stderr)
        print("  python recommendations.py 'a*kate mulgrew'", file=sys.stderr)
        print("  python recommendations.py 'a*mulgrew*'", file=sys.stderr)
        print("  python recommendations.py 't*justified'", file=sys.stderr)
        print("  python recommendations.py 't*justified*'", file=sys.stderr)
        print("  python recommendations.py 'similar/t*justified'", file=sys.stderr)
        sys.exit(1)
    
    command = sys.argv[1]
    
    # Actor search handler
    if command.startswith('a*'):
        actor_search = command[2:]
        is_wildcard = actor_search.endswith('*')
        if is_wildcard:
            actor_search = actor_search[:-1].strip()
        if not actor_search:
            print("Error: Actor name required", file=sys.stderr)
            sys.exit(1)
        search_tmdb_actor(actor_search, is_wildcard)
        sys.exit(0)
    
    # Title search handler
    if command.startswith('t*'):
        title_search = command[2:]
        is_wildcard = title_search.endswith('*')
        if is_wildcard:
            title_search = title_search[:-1].strip()
        if not title_search:
            print("Error: Title required", file=sys.stderr)
            sys.exit(1)
        search_tmdb_title(title_search, is_wildcard)
        sys.exit(0)
    
    # Similar content handler
    if command.startswith('similar/'):
        filter_string = command[8:]
        filters = parse_filters(filter_string)
        if 't' not in filters:
            print("Error: Title filter (t*) required", file=sys.stderr)
            sys.exit(1)
        title = filters['t']
        content_type = filters.get('type', None)
        year = filters.get('y') or filters.get('ya')
        
        print(f"RECOMMENDATIONS FOR: {title.upper()}", file=sys.stdout)
        print("", file=sys.stdout)
        content = search_tmdb_content(title, content_type, year)
        if not content:
            print(f"No content found on TMDB matching '{title}'", file=sys.stdout)
            sys.exit(0)
        
        actual_type = 'tv' if 'first_air_date' in content else 'movie'
        tmdb_id = content['id']
        matched_title = content.get('name') if actual_type == 'tv' else content.get('title')
        print(f"Found on TMDB: {matched_title}", file=sys.stdout)
        print(f"Getting similar {actual_type} content...", file=sys.stdout)
        print("", file=sys.stdout)
        
        similar_items = get_similar_content(tmdb_id, actual_type)
        if not similar_items:
            print("No similar content found on TMDB", file=sys.stdout)
            sys.exit(0)
        
        print(f"Similar {actual_type.upper()} content ({len(similar_items)} results):", file=sys.stdout)
        print("", file=sys.stdout)
        for item in similar_items:
            formatted = format_result(item, actual_type)
            print(formatted, file=sys.stdout)
        print("", file=sys.stdout)
        print("NOTE: These are TMDB recommendations, not from your local database.", file=sys.stdout)
        sys.exit(0)
    
    # Legacy actor handler
    if command.startswith('actor/'):
        actor_name = command[6:]
        if not actor_name:
            print("Error: Actor name required", file=sys.stderr)
            sys.exit(1)
        search_tmdb_actor(actor_name, wildcard=False)
        sys.exit(0)
    
    # Unknown command
    print(f"Unknown command: {command}", file=sys.stderr)
    print("Valid commands:", file=sys.stderr)
    print("  a*[name] or a*[name]*       - Actor search", file=sys.stderr)
    print("  t*[title] or t*[title]*     - Title search", file=sys.stderr)
    print("  similar/t*[title][/filters] - Similar content", file=sys.stderr)
    sys.exit(1)

def search_tmdb_actor(actor_name: str, wildcard: bool = False):
    """Search TMDB for actors with fuzzy matching."""
    try:
        print(f"TMDB ACTOR SEARCH: {actor_name.upper()}", file=sys.stdout)
        if wildcard:
            print("(Wildcard search - showing multiple matches)", file=sys.stdout)
        print("", file=sys.stdout)
        
        endpoint = f"{TMDB_BASE_URL}/search/person"
        params = {'api_key': TMDB_API_KEY, 'query': actor_name, 'include_adult': False}
        
        response = requests.get(endpoint, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()
        results = data.get('results', [])
        
        # Enhanced fuzzy matching
        if not results and ' ' in actor_name:
            parts = actor_name.split()
            params['query'] = parts[-1]
            response = requests.get(endpoint, params=params, timeout=10)
            data = response.json()
            results = data.get('results', [])
            
            if results:
                import difflib
                filtered = []
                for person in results:
                    name_lower = person.get('name', '').lower()
                    search_lower = actor_name.lower()
                    if parts[-1].lower() in name_lower:
                        ratio = difflib.SequenceMatcher(None, search_lower, name_lower).ratio()
                        if ratio > 0.5:
                            person['similarity'] = ratio
                            filtered.append(person)
                results = sorted(filtered, key=lambda x: x.get('similarity', 0), reverse=True)
        
        if not results:
            print(f"No actors found matching '{actor_name}'", file=sys.stdout)
            print("", file=sys.stdout)
            print("Tips:", file=sys.stdout)
            print("  - Try just the last name", file=sys.stdout)
            print("  - Check spelling", file=sys.stdout)
            if not wildcard:
                print(f"  - Use wildcard: print/tmdb/a*{actor_name}*", file=sys.stdout)
            return
        
        if wildcard:
            print(f"Found {len(results)} actors:", file=sys.stdout)
            print("", file=sys.stdout)
            for i, person in enumerate(results[:15], 1):
                name = person.get('name', 'Unknown')
                known_for_list = person.get('known_for', [])
                known_for = ""
                if known_for_list:
                    titles = [item.get('title', item.get('name', '')) for item in known_for_list[:2]]
                    titles = [t for t in titles if t]
                    if titles:
                        known_for = f" - Known for: {', '.join(titles)}"
                similarity = person.get('similarity')
                similarity_str = f" [{int(similarity*100)}% match]" if similarity else ""
                print(f"{i:2}. {name}{known_for}{similarity_str}", file=sys.stdout)
            if len(results) > 15:
                print(f"    ... and {len(results) - 15} more", file=sys.stdout)
        else:
            person = results[0]
            name = person.get('name', 'Unknown')
            person_id = person.get('id')
            print(f"Best Match: {name}", file=sys.stdout)
            
            person_endpoint = f"{TMDB_BASE_URL}/person/{person_id}"
            person_params = {'api_key': TMDB_API_KEY}
            person_response = requests.get(person_endpoint, params=person_params, timeout=10)
            person_data = person_response.json()
            
            birthday = person_data.get('birthday', 'Unknown')
            place_of_birth = person_data.get('place_of_birth', 'Unknown')
            known_for_department = person_data.get('known_for_department', 'Unknown')
            
            print(f"  Born: {birthday} in {place_of_birth}", file=sys.stdout)
            print(f"  Known for: {known_for_department}", file=sys.stdout)
            print("", file=sys.stdout)
            
            credits_endpoint = f"{TMDB_BASE_URL}/person/{person_id}/combined_credits"
            credits_response = requests.get(credits_endpoint, params=person_params, timeout=10)
            credits_data = credits_response.json()
            cast_credits = credits_data.get('cast', [])
            
            if cast_credits:
                sorted_credits = sorted(cast_credits, key=lambda x: (x.get('vote_count', 0), x.get('popularity', 0)), reverse=True)
                print(f"Notable Filmography ({len(sorted_credits)} credits):", file=sys.stdout)
                print("", file=sys.stdout)
                
                for i, credit in enumerate(sorted_credits[:20], 1):
                    title = credit.get('title') or credit.get('name', 'Unknown')
                    year = ''
                    if credit.get('release_date'):
                        year = credit['release_date'][:4]
                    elif credit.get('first_air_date'):
                        year = credit['first_air_date'][:4]
                    year_str = f" ({year})" if year else ""
                    character = credit.get('character', '')
                    character_str = f" as {character}" if character else ""
                    media_type = credit.get('media_type', '').upper()
                    type_indicator = "[M]" if media_type == "MOVIE" else "[S]" if media_type == "TV" else "[?]"
                    print(f"  {i:2}. {type_indicator} {title}{year_str}{character_str}", file=sys.stdout)
                
                if len(sorted_credits) > 20:
                    print(f"      ... and {len(sorted_credits) - 20} more credits", file=sys.stdout)
        
        print("", file=sys.stdout)
        print("NOTE: Data from The Movie Database (TMDB).", file=sys.stdout)
        print("Use standard search (print/a*name) to check your local database.", file=sys.stdout)
        
    except Exception as e:
        print(f"Error searching TMDB: {e}", file=sys.stderr)


def search_tmdb_title(title: str, wildcard: bool = False):
    """Search TMDB for titles with exact or wildcard matching."""
    try:
        print(f"TMDB TITLE SEARCH: {title.upper()}", file=sys.stdout)
        if wildcard:
            print("(Wildcard search - showing multiple matches)", file=sys.stdout)
        print("", file=sys.stdout)
        
        movie_endpoint = f"{TMDB_BASE_URL}/search/movie"
        movie_params = {'api_key': TMDB_API_KEY, 'query': title, 'include_adult': False}
        movie_response = requests.get(movie_endpoint, params=movie_params, timeout=10)
        movie_response.raise_for_status()
        movie_results = movie_response.json().get('results', [])
        
        tv_endpoint = f"{TMDB_BASE_URL}/search/tv"
        tv_params = {'api_key': TMDB_API_KEY, 'query': title, 'include_adult': False}
        tv_response = requests.get(tv_endpoint, params=tv_params, timeout=10)
        tv_response.raise_for_status()
        tv_results = tv_response.json().get('results', [])
        
        all_results = []
        for movie in movie_results:
            movie['content_type'] = 'movie'
            all_results.append(movie)
        for show in tv_results:
            show['content_type'] = 'tv'
            all_results.append(show)
        
        all_results.sort(key=lambda x: x.get('popularity', 0), reverse=True)
        
        if not all_results:
            print(f"No titles found matching '{title}'", file=sys.stdout)
            print("", file=sys.stdout)
            print("Tips:", file=sys.stdout)
            print("  - Check spelling", file=sys.stdout)
            print("  - Try alternate title", file=sys.stdout)
            if not wildcard:
                print(f"  - Use wildcard: print/tmdb/t*{title}*", file=sys.stdout)
            return
        
        if wildcard:
            print(f"Found {len(all_results)} titles:", file=sys.stdout)
            print("", file=sys.stdout)
            for i, item in enumerate(all_results[:20], 1):
                formatted = format_result(item, item['content_type'])
                print(f"{i:2}. {formatted}", file=sys.stdout)
            if len(all_results) > 20:
                print(f"    ... and {len(all_results) - 20} more", file=sys.stdout)
        else:
            item = all_results[0]
            formatted = format_result(item, item['content_type'])
            print(f"Best Match:", file=sys.stdout)
            print(f"  {formatted}", file=sys.stdout)
            print("", file=sys.stdout)
            overview = item.get('overview', '')
            if overview:
                print("Overview:", file=sys.stdout)
                print(f"  {overview}", file=sys.stdout)
                print("", file=sys.stdout)
        
        print("", file=sys.stdout)
        print("NOTE: Data from The Movie Database (TMDB).", file=sys.stdout)
        print("Use standard search (print/t*title) to check your local database.", file=sys.stdout)
        
    except Exception as e:
        print(f"Error searching TMDB: {e}", file=sys.stderr)


def search_actor(actor_name):
    """
    Search TMDb for actors matching the given name.
    Enhanced fuzzy matching with multiple search strategies.
    """
    try:
        print(f"Searching TMDb for actor: {actor_name}")
        print("")
        
        # Strategy 1: Direct search
        endpoint = f"{TMDB_BASE_URL}/search/person"
        params = {
            'api_key': TMDB_API_KEY,
            'query': actor_name,
            'include_adult': False
        }
        
        response = requests.get(endpoint, params=params, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        results = data.get('results', [])
        
        # Strategy 2: If no results, try common variations
        if not results and ' ' in actor_name:
            parts = actor_name.split()
            # Try last name only
            params['query'] = parts[-1]
            response = requests.get(endpoint, params=params, timeout=10)
            data = response.json()
            results = data.get('results', [])
            
            # Filter to keep only those matching the search pattern roughly
            if results:
                import difflib
                filtered = []
                for person in results:
                    name_lower = person.get('name', '').lower()
                    search_lower = actor_name.lower()
                    # Check if last name matches and first name is similar
                    if parts[-1].lower() in name_lower:
                        ratio = difflib.SequenceMatcher(None, search_lower, name_lower).ratio()
                        if ratio > 0.6:  # 60% similarity threshold
                            person['similarity'] = ratio
                            filtered.append(person)
                
                # Sort by similarity
                results = sorted(filtered, key=lambda x: x.get('similarity', 0), reverse=True)
        
        if not results:
            print(f"No actors found matching '{actor_name}'")
            print("")
            print("Tips:")
            print("  - Try just the last name")
            print("  - Check spelling (missing letters)")
            print("  - Try the full name")
            print("")
            print("Example: 'willis' or 'bruce willis'")
            return
        
        # Display results
        print(f"Found {len(results)} actors matching '{actor_name}':")
        print("")
        
        for i, person in enumerate(results[:10], 1):
            name = person.get('name', 'Unknown')
            known_for_list = person.get('known_for', [])
            
            # Get known_for titles
            known_for = ""
            if known_for_list:
                titles = [item.get('title', item.get('name', '')) for item in known_for_list[:2]]
                titles = [t for t in titles if t]
                if titles:
                    known_for = f" - Known for: {', '.join(titles)}"
            
            # Show similarity score if available
            similarity = person.get('similarity')
            similarity_str = f" [{int(similarity*100)}% match]" if similarity else ""
            
            print(f"{i:2}. {name}{known_for}{similarity_str}")
        
        print("")
        print("To search your local database, use the exact name:")
        print(f"  print/a*{results[0].get('name', 'Unknown')}")
        print("")
        
    except Exception as e:
        print(f"Error searching TMDb: {e}")



if __name__ == "__main__":
    main()