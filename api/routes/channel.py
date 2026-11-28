import os
import requests
from flask import Blueprint, jsonify, request, current_app
from routes.auth import permission_required, token_required

channel_bp = Blueprint('channel', __name__)

BOT_INTERNAL_URL = os.getenv('BOT_INTERNAL_URL', 'http://bot:8080')

@channel_bp.route('/', methods=['GET'])
@token_required
@permission_required('manage_guild')
def list_channels():
    "Get channel that are available for configuration"
    db = current_app.db
    channel = []
    allowed_channels = db.list_allowed_channels(int(os.getenv('GUILD_ID')))
    for channel_cfg in allowed_channels:
        c_id = channel_cfg.get('channel_id')
        mode = channel_cfg.get('cmd_mode')
        if not c_id:
            continue
            
        try:
             resp = requests.get(f'{BOT_INTERNAL_URL}/channel_name?id={c_id}', timeout=2)
             if resp.status_code == 200:
                 name = resp.json().get('name')
                 allowed_commands = channel_cfg.get('allowed_commands', [])
                 channel.append({"id": c_id, "name": name, "allowed_commands": allowed_commands, "cmd_mode": mode})
             else:
                 channel.append({"id": c_id, "name": "Unknown Channel", "allowed_commands": [], "cmd_mode": ""})
        except Exception as e:
             current_app.logger.warning(f"Failed to fetch name for channel {c_id}: {e}")
             channel.append({"id": c_id, "name": "Unknown Channel", "allowed_commands": [], "cmd_mode": ""})

    return jsonify({"channels": channel}), 200


@channel_bp.route('/<channel_id>', methods=['PATCH'])
@token_required
@permission_required('manage_guild')
def update_channel_commands(channel_id):
    """Add or remove a command from a channel's allowed list"""
    data = request.get_json()
    action = data.get('action')
    command = data.get('command')
    
    if not action or not command:
        return jsonify({'error': 'Missing action or command'}), 400
        
    if action not in ['add', 'remove']:
        return jsonify({'error': 'Invalid action'}), 400
        
    db = current_app.db
    guild_id = int(os.getenv('GUILD_ID'))
    try:
        channel_id = int(channel_id)
    except ValueError:
        return jsonify({'error': 'Invalid channel id'}), 400

    if action == 'add':
        changed = db.add_channel_command(guild_id, channel_id, command)
    else:
        changed = db.remove_channel_command(guild_id, channel_id, command)

    if not changed:
        return jsonify({'error': 'Channel not found or no changes made'}), 404
        
    return jsonify({'success': True, 'action': action, 'command': command}), 200
