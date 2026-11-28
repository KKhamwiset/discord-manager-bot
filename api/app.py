import os
from flask import Flask
from flask_cors import CORS
from dotenv import load_dotenv
from db import Database
# Load environment variables
load_dotenv()


def create_app():
    app = Flask(__name__)
    
    # Configuration
    jwt_secret = os.getenv('JWT_SECRET')
    if not jwt_secret or not jwt_secret.strip():
        raise RuntimeError('JWT_SECRET is required')
    app.config['SECRET_KEY'] = jwt_secret
    app.config['DATABASE_URL'] = os.getenv('DATABASE_URL')
    if not app.config['DATABASE_URL']:
        raise RuntimeError('DATABASE_URL is required')
    
    # Discord OAuth2 config
    app.config['DISCORD_CLIENT_ID'] = os.getenv('DISCORD_CLIENT_ID')
    app.config['DISCORD_CLIENT_SECRET'] = os.getenv('DISCORD_CLIENT_SECRET')
    app.config['OAUTH_REDIRECT_URI'] = os.getenv('OAUTH_REDIRECT_URI')
    app.url_map.strict_slashes = False

    

    CORS(app, origins=[
        os.getenv('FRONTEND_URL')
    ], supports_credentials=True)
    
    # PostgreSQL connection pool
    app.db = Database(app.config['DATABASE_URL'])
    
    # Register blueprints
    from routes.auth import auth_bp
    from routes.stats import stats_bp
    from routes.commands import commands_bp
    from routes.channel import channel_bp
    
    app.register_blueprint(auth_bp, url_prefix='/api/auth')
    app.register_blueprint(stats_bp, url_prefix='/api/stats')
    app.register_blueprint(commands_bp, url_prefix='/api/commands')
    app.register_blueprint(channel_bp, url_prefix='/api/channels')
    
    # Health check endpoint
    @app.route('/health')
    def health():
        return {'status': 'healthy'}, 200
    
    @app.route('/')
    def home():
        return {'message': 'Discord Bot API', 'version': '1.0.0'}, 200
    
    return app


if __name__ == '__main__':
    from waitress import serve
    app = create_app()
    port = int(os.getenv('PORT', 5000))
    print(f"🚀 Flask API running on port {port}")
    serve(app, host='0.0.0.0', port=port)
