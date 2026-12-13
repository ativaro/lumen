"""Retired local MCP tools cannot read or mutate the old project library."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from lumen_mcp_tools import invoke,DEFINITIONS
from test_mcp import mcp
from tools_data import Library

class ProjectActionsTest(unittest.TestCase):

    def test_stdio_catalog_never_advertises_retired_tools(self):
        for enabled,project_only in (('0','0'),('1','0'),('0','1')):
            result=subprocess.run([sys.executable,mcp.__file__],input=json.dumps(dict(jsonrpc='2.0',id=1,method='tools/list'))+'\n',env=dict(os.environ,LUMEN_MCP_ACTIONS=enabled,LUMEN_MCP_PROJECT_ACTIONS=project_only),text=True,capture_output=True,check=True)
            names={tool['name'] for tool in json.loads(result.stdout)['result']['tools']}
            self.assertFalse(any(name.startswith(('lumen_project_', 'lumen_projects_')) for name in names))
            self.assertIn('lumen_memory_read',names)

    def test_installed_project_skill_uses_discovered_server_contracts(self):
        text=Path(__file__).resolve().parents[1].joinpath('opencode-skill/lumen-projects/SKILL.md').read_text()
        self.assertIn('lumen_server_tools',text)
        self.assertNotIn('LUMEN_MCP_PROJECT_ACTIONS',text)
