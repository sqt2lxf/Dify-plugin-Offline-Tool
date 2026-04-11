#!/usr/bin/env python3
"""
Dify Plugin Offline Tool - 启动入口
Dify插件离线打包导入工具

使用方法:
    python start.py              # 启动Web界面模式
    python start.py --port 8080  # 指定端口
    python start.py --desktop    # 启动桌面应用模式（需要 pywebview）
"""

import os
import sys
import argparse
import subprocess

def check_and_install_deps():
    """检查并安装依赖（默认使用国内镜像源）"""
    # 模块名 -> pip包名 的映射
    mod_to_pkg = {
        'flask': 'flask',
        'requests': 'requests',
        'yaml': 'pyyaml',
    }
    missing_pkgs = []

    for mod, pkg in mod_to_pkg.items():
        try:
            __import__(mod)
        except ImportError:
            missing_pkgs.append(pkg)

    if missing_pkgs:
        mirror = "https://mirrors.aliyun.com/pypi/simple/"
        trusted = "mirrors.aliyun.com"
        print(f"正在安装缺失的依赖: {', '.join(missing_pkgs)}...")
        print(f"使用镜像源: {mirror}")
        subprocess.check_call([
            sys.executable, "-m", "pip", "install",
            *missing_pkgs,
            "-i", mirror,
            "--trusted-host", trusted,
            "-q"
        ])
        print("依赖安装完成！")

def main():
    parser = argparse.ArgumentParser(description='Dify插件离线打包导入工具')
    parser.add_argument('--host', default='127.0.0.1', help='监听地址 (默认: 127.0.0.1)')
    parser.add_argument('--port', type=int, default=5678, help='监听端口 (默认: 5678)')
    parser.add_argument('--debug', action='store_true', help='调试模式')
    parser.add_argument('--no-browser', action='store_true', help='不自动打开浏览器')
    parser.add_argument('--desktop', action='store_true', help='桌面应用模式 (需要 pywebview)')
    args = parser.parse_args()

    # 检查依赖
    check_and_install_deps()

    # 添加项目目录到路径
    project_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, project_dir)

    if args.desktop:
        try:
            import webview
            from app import app

            print("正在启动桌面应用模式...")

            def start_server():
                app.run(host=args.host, port=args.port, debug=False, threaded=True, use_reloader=False)

            import threading
            server_thread = threading.Thread(target=start_server, daemon=True)
            server_thread.start()

            # 等待服务器启动
            import time
            time.sleep(2)

            webview.create_window(
                'Dify Plugin Offline Tool',
                f'http://{args.host}:{args.port}',
                width=1200,
                height=800,
                min_size=(900, 600),
            )
            webview.start()

        except ImportError:
            print("桌面模式需要 pywebview，正在安装...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "pywebview", "--break-system-packages"])
            print("安装完成，请重新运行 --desktop")
            sys.exit(1)
    else:
        from app import run_server
        run_server(
            host=args.host,
            port=args.port,
            debug=args.debug,
            open_browser=not args.no_browser,
        )

if __name__ == '__main__':
    main()
