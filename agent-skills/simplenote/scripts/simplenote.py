#!/usr/bin/env python3
"""
Simplenote CLI - Read, search, create, and update notes.
Requires SIMPLENOTE_EMAIL and SIMPLENOTE_PASSWORD environment variables.
"""

import argparse
import json
import os
import sys
from datetime import datetime

# Add venv to path
script_dir = os.path.dirname(os.path.abspath(__file__))
venv_site_packages = os.path.join(script_dir, '.venv', 'lib')
for p in os.listdir(venv_site_packages) if os.path.exists(venv_site_packages) else []:
    if p.startswith('python'):
        sys.path.insert(0, os.path.join(venv_site_packages, p, 'site-packages'))

from simplenote import Simplenote


def get_client():
    """Get authenticated Simplenote client."""
    email = os.environ.get('SIMPLENOTE_EMAIL')
    password = os.environ.get('SIMPLENOTE_PASSWORD')
    
    if not email or not password:
        print(json.dumps({
            "error": "Missing credentials",
            "message": "Set SIMPLENOTE_EMAIL and SIMPLENOTE_PASSWORD environment variables"
        }))
        sys.exit(1)
    
    return Simplenote(email, password)


def format_note(note):
    """Format a note for output."""
    content = note.get('content', '')
    lines = content.split('\n')
    title = lines[0][:80] if lines else '(untitled)'
    
    # Parse modification date
    modifydate = note.get('modifydate', 0)
    try:
        modified = datetime.fromtimestamp(float(modifydate)).isoformat()
    except:
        modified = None
    
    return {
        "key": note.get('key'),
        "title": title,
        "content": content,
        "modified": modified,
        "deleted": note.get('deleted', 0) == 1,
        "version": note.get('version')
    }


def list_notes(search=None, limit=20):
    """List notes, optionally filtered by search term."""
    client = get_client()
    
    if search:
        notes, status = client.get_note_list(search=search)
    else:
        notes, status = client.get_note_list()
    
    if status != 0:
        return {"error": "Failed to fetch notes", "status": status}
    
    # Filter out deleted notes and limit results
    active_notes = [n for n in notes if n.get('deleted', 0) != 1]
    
    # Sort by modification date (most recent first)
    active_notes.sort(key=lambda n: float(n.get('modifydate', 0)), reverse=True)
    
    # Limit and format
    results = []
    for note in active_notes[:limit]:
        formatted = format_note(note)
        # For list view, truncate content
        formatted['preview'] = formatted['content'][:200] + '...' if len(formatted['content']) > 200 else formatted['content']
        del formatted['content']
        results.append(formatted)
    
    return results


def read_note(key):
    """Read a specific note by key."""
    client = get_client()
    note, status = client.get_note(key)
    
    if status != 0:
        return {"error": "Failed to fetch note", "key": key, "status": status}
    
    return format_note(note)


def create_note(title, content=None):
    """Create a new note."""
    client = get_client()
    
    # Simplenote uses first line as title
    if content:
        full_content = f"{title}\n\n{content}"
    else:
        full_content = title
    
    note, status = client.add_note(full_content)
    
    if status != 0:
        return {"error": "Failed to create note", "status": status}
    
    return {
        "success": True,
        "message": f"Created note: {title}",
        "note": format_note(note)
    }


def update_note(key, content):
    """Update a note's content (replaces entire content)."""
    client = get_client()
    
    # First fetch the note to get current version
    note, status = client.get_note(key)
    if status != 0:
        return {"error": "Failed to fetch note for update", "key": key, "status": status}
    
    note['content'] = content
    updated_note, status = client.update_note(note)
    
    if status != 0:
        return {"error": "Failed to update note", "status": status}
    
    return {
        "success": True,
        "message": "Note updated",
        "note": format_note(updated_note)
    }


def append_note(key, content):
    """Append content to an existing note."""
    client = get_client()
    
    note, status = client.get_note(key)
    if status != 0:
        return {"error": "Failed to fetch note", "key": key, "status": status}
    
    note['content'] = note.get('content', '') + '\n' + content
    updated_note, status = client.update_note(note)
    
    if status != 0:
        return {"error": "Failed to update note", "status": status}
    
    return {
        "success": True,
        "message": "Content appended to note",
        "note": format_note(updated_note)
    }


def delete_note(key):
    """Move a note to trash."""
    client = get_client()
    
    note, status = client.trash_note(key)
    
    if status != 0:
        return {"error": "Failed to delete note", "key": key, "status": status}
    
    return {
        "success": True,
        "message": "Note moved to trash",
        "key": key
    }


def main():
    parser = argparse.ArgumentParser(description='Simplenote CLI')
    subparsers = parser.add_subparsers(dest='command', help='Commands')
    
    # List command
    list_parser = subparsers.add_parser('list', help='List notes')
    list_parser.add_argument('--search', '-s', help='Search term')
    list_parser.add_argument('--limit', '-n', type=int, default=20, help='Max notes to return')
    
    # Read command
    read_parser = subparsers.add_parser('read', help='Read a note')
    read_parser.add_argument('key', help='Note key')
    
    # Create command
    create_parser = subparsers.add_parser('create', help='Create a note')
    create_parser.add_argument('title', help='Note title')
    create_parser.add_argument('--content', '-c', help='Note content')
    
    # Update command
    update_parser = subparsers.add_parser('update', help='Update a note')
    update_parser.add_argument('key', help='Note key')
    update_parser.add_argument('--content', '-c', required=True, help='New content')
    
    # Append command
    append_parser = subparsers.add_parser('append', help='Append to a note')
    append_parser.add_argument('key', help='Note key')
    append_parser.add_argument('--content', '-c', required=True, help='Content to append')
    
    # Delete command
    delete_parser = subparsers.add_parser('delete', help='Delete a note (move to trash)')
    delete_parser.add_argument('key', help='Note key')
    
    args = parser.parse_args()
    
    if args.command == 'list':
        result = list_notes(search=args.search, limit=args.limit)
    elif args.command == 'read':
        result = read_note(args.key)
    elif args.command == 'create':
        result = create_note(args.title, content=args.content)
    elif args.command == 'update':
        result = update_note(args.key, args.content)
    elif args.command == 'append':
        result = append_note(args.key, args.content)
    elif args.command == 'delete':
        result = delete_note(args.key)
    else:
        parser.print_help()
        sys.exit(1)
    
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
