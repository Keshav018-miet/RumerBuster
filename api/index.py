import sys
import os

# Resolve root directory (parent of api/) and ensure it is on sys.path
api_dir = os.path.abspath(os.path.dirname(__file__))
root_dir = os.path.dirname(api_dir)
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from app import app  # noqa: E402

# Explicitly point Flask to the single-source-of-truth root templates/ and static/ folders
root_templates = os.path.join(root_dir, 'templates')
root_static = os.path.join(root_dir, 'static')
if os.path.exists(root_templates):
    app.template_folder = root_templates
if os.path.exists(root_static):
    app.static_folder = root_static
# Keep debug off in serverless Vercel entrypoints so tracebacks never leak publicly
app.config['PROPAGATE_EXCEPTIONS'] = False
