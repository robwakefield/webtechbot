"""Agno AgentOS application served through the AG-UI protocol."""

from dotenv import load_dotenv
from agent_app import create_agent_os
from frontend import mount_web_dist

load_dotenv()

app = create_agent_os().get_app()
mount_web_dist(app)
