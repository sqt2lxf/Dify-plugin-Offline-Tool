"""
Dify Plugin Offline Tool - Flask Web Backend
Dify插件离线打包导入工具 - Flask Web后端
"""

import os
import sys
import json
import uuid
import logging
import threading
from functools import wraps
from flask import Flask, request, jsonify, send_file, send_from_directory

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.plugin_tool import tool_instance

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__,
            template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates'),
            static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static'))

app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # 500MB

# CORS support
@app.after_request
def add_cors_headers(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
    return response

@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({"status": "ok", "version": "1.0.0"})

@app.route('/api/system/info', methods=['GET'])
def system_info():
    return jsonify(tool_instance.get_system_info())

@app.route('/api/system/config', methods=['GET'])
def get_config():
    return jsonify(tool_instance.get_config())

@app.route('/api/system/config', methods=['POST'])
def set_config():
    data = request.json
    proxy = data.get('proxy', '')
    return jsonify(tool_instance.set_proxy(proxy))

@app.route('/api/system/dependencies', methods=['GET'])
def check_deps():
    return jsonify(tool_instance.check_dependencies())

@app.route('/api/system/dependencies/install', methods=['POST'])
def install_dep():
    data = request.json
    return jsonify(tool_instance.install_dependency(data.get('name', '')))

# ==================== Marketplace ====================

@app.route('/api/marketplace/search', methods=['GET'])
def search_plugins():
    keyword = request.args.get('keyword', '')
    category = request.args.get('category', '')
    page = int(request.args.get('page', 1))
    page_size = int(request.args.get('page_size', 50))
    return jsonify(tool_instance.search_marketplace_plugins(keyword, category, page, page_size))

@app.route('/api/marketplace/versions', methods=['GET'])
def get_versions():
    identifier = request.args.get('identifier', '')
    return jsonify(tool_instance.get_plugin_versions(identifier))

@app.route('/api/marketplace/download', methods=['POST'])
def download_plugin():
    data = request.json
    author = data.get('author', '')
    name = data.get('name', '')
    version = data.get('version', '')
    platform = data.get('platform', '')
    package_url = data.get('package_url', '')
    return jsonify(tool_instance.download_plugin_from_marketplace(author, name, version, package_url, platform))

# ==================== 插件包操作 ====================

@app.route('/api/plugin/parse', methods=['POST'])
def parse_plugin():
    data = request.json
    pkg_path = data.get('path', '')
    return jsonify(tool_instance.parse_difypkg(pkg_path))

@app.route('/api/plugin/repackage', methods=['POST'])
def repackage_plugin():
    data = request.json
    pkg_path = data.get('path', '')
    platform = data.get('platform', '')
    pip_mirror = data.get('pip_mirror', 'https://pypi.org/simple')
    suffix = data.get('suffix', 'offline')
    return jsonify(tool_instance.repackage_for_offline(pkg_path, platform, pip_mirror, suffix))

# ==================== Dify 服务器 ====================

@app.route('/api/dify/login', methods=['POST'])
def dify_login():
    """通过邮箱密码登录 Dify，获取 access_token"""
    data = request.json
    return jsonify(tool_instance.dify_login(
        data.get('base_url', ''),
        data.get('email', ''),
        data.get('password', ''),
    ))

@app.route('/api/dify/test', methods=['POST'])
def test_connection():
    data = request.json
    return jsonify(tool_instance.test_dify_connection(
        data.get('base_url', ''),
        data.get('api_key', ''),
        data.get('auth_type', 'console')
    ))

@app.route('/api/dify/plugins', methods=['POST'])
def list_dify_plugins():
    data = request.json
    return jsonify(tool_instance.get_dify_plugins(
        data.get('base_url', ''),
        data.get('api_key', ''),
        data.get('auth_type', 'console'),
        data.get('page', 1),
        data.get('page_size', 50)
    ))

@app.route('/api/dify/upload', methods=['POST'])
def upload_to_dify():
    data = request.json
    return jsonify(tool_instance.upload_plugin_to_dify(
        data.get('base_url', ''),
        data.get('api_key', ''),
        data.get('pkg_path', ''),
        data.get('auth_type', 'console'),
        data.get('verify_signature', False),
        data.get('daemon_key', ''),
        data.get('daemon_port', 5002)
    ))

@app.route('/api/dify/upload-local', methods=['POST'])
def upload_local_pkg():
    """上传本地.difypkg文件到Dify服务器"""
    base_url = request.form.get('base_url', '')
    api_key = request.form.get('api_key', '')
    auth_type = request.form.get('auth_type', 'console')
    verify_signature = request.form.get('verify_signature', 'false') == 'true'
    daemon_key = request.form.get('daemon_key', '')
    daemon_port = int(request.form.get('daemon_port', 5002))

    if 'file' not in request.files:
        return jsonify({"success": False, "message": "未选择文件"})

    file = request.files['file']
    if file.filename == '':
        return jsonify({"success": False, "message": "未选择文件"})

    # 保存临时文件
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False, suffix='.difypkg') as tmp:
        file.save(tmp.name)
        tmp_path = tmp.name

    try:
        result = tool_instance.upload_plugin_to_dify(
            base_url, api_key, tmp_path, auth_type, verify_signature, daemon_key, daemon_port
        )
        return jsonify(result)
    finally:
        os.unlink(tmp_path)

@app.route('/api/dify/uninstall', methods=['POST'])
def uninstall_plugin():
    data = request.json
    return jsonify(tool_instance.uninstall_plugin(
        data.get('base_url', ''),
        data.get('api_key', ''),
        data.get('plugin_installation_id', ''),
        data.get('auth_type', 'console')
    ))

# ==================== 本地导出管理 ====================

@app.route('/api/exports', methods=['GET'])
def list_exports():
    return jsonify(tool_instance.get_exported_plugins())

@app.route('/api/exports/delete', methods=['POST'])
def delete_export():
    data = request.json
    return jsonify(tool_instance.delete_exported_plugin(data.get('filename', '')))

@app.route('/api/exports/open', methods=['POST'])
def open_export_folder():
    data = request.json
    tool_instance.open_folder(data.get('path', ''))
    return jsonify({"success": True})

@app.route('/api/exports/download/<filename>', methods=['GET'])
def download_export(filename):
    filepath = os.path.join(tool_instance.export_dir, filename)
    if os.path.exists(filepath):
        return send_file(filepath, as_attachment=True, download_name=filename)
    return jsonify({"success": False, "message": "文件不存在"}), 404

# ==================== 本地文件上传 ====================

@app.route('/api/upload', methods=['POST'])
def upload_file():
    """上传.difypkg文件到工具的临时目录"""
    if 'file' not in request.files:
        return jsonify({"success": False, "message": "未选择文件"})

    file = request.files['file']
    if file.filename == '':
        return jsonify({"success": False, "message": "未选择文件"})

    if not file.filename.endswith('.difypkg'):
        return jsonify({"success": False, "message": "仅支持 .difypkg 文件"})

    save_path = os.path.join(tool_instance.temp_dir, file.filename)
    file.save(save_path)

    return jsonify({
        "success": True,
        "data": {
            "filename": file.filename,
            "path": save_path,
            "size": os.path.getsize(save_path)
        }
    })

@app.route('/api/upload/batch', methods=['POST'])
def upload_batch():
    """批量上传.difypkg文件"""
    files = request.files.getlist('files')
    results = []

    for file in files:
        if file.filename.endswith('.difypkg'):
            save_path = os.path.join(tool_instance.temp_dir, file.filename)
            file.save(save_path)
            results.append({
                "success": True,
                "filename": file.filename,
                "path": save_path,
                "size": os.path.getsize(save_path)
            })
        else:
            results.append({
                "success": False,
                "filename": file.filename,
                "message": "不支持的文件格式"
            })

    return jsonify({"success": True, "data": results})


# ==================== 前端页面 ====================

@app.route('/')
def index():
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates'),
        'index.html'
    )

@app.route('/<path:path>')
def static_files(path):
    return send_from_directory(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static'),
        path
    )


def run_server(host='127.0.0.1', port=5678, debug=False, open_browser=True):
    """启动Web服务器"""
    import webbrowser
    import threading

    url = f"http://{host}:{port}"

    if open_browser:
        def open_browser_delayed():
            import time
            time.sleep(1.5)
            webbrowser.open(url)
        threading.Thread(target=open_browser_delayed, daemon=True).start()

    logger.info(f"🚀 Dify插件离线工具已启动: {url}")
    app.run(host=host, port=port, debug=debug, threaded=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Dify插件离线打包导入工具')
    parser.add_argument('--host', default='127.0.0.1', help='监听地址')
    parser.add_argument('--port', type=int, default=5678, help='监听端口')
    parser.add_argument('--debug', action='store_true', help='调试模式')
    parser.add_argument('--no-browser', action='store_true', help='不自动打开浏览器')
    args = parser.parse_args()

    run_server(
        host=args.host,
        port=args.port,
        debug=args.debug,
        open_browser=not args.no_browser
    )
