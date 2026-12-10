"""
Dify Plugin Offline Tool - Core Backend
Dify插件离线打包导入工具 - 核心后端模块
"""

import os
import sys
import json
import zipfile
import shutil
import subprocess
import tempfile
import re
import platform
import time
import hashlib
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

import requests
import yaml
import os
import urllib3

# 禁用 SSL 不安全请求的警告
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

MARKETPLACE_BASE_URL = "https://marketplace.dify.ai"
MARKETPLACE_MANIFEST_URL = f"{MARKETPLACE_BASE_URL}/api/v1/dist/plugins/manifest.json"
MARKETPLACE_PLUGIN_DOWNLOAD_URL = f"{MARKETPLACE_BASE_URL}/api/v1/plugins/download"


def _get_proxy_env_dict():
    """
    获取供 subprocess（pip 等）使用的代理环境变量字典
    从用户配置或环境变量中读取
    """
    env = {}
    for key in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        val = os.environ.get(key, '')
        if val:
            if key.upper().startswith('HTTP'):
                env['HTTP_PROXY'] = val
                env['http_proxy'] = val
            elif key.upper().startswith('HTTPS'):
                env['HTTPS_PROXY'] = val
                env['https_proxy'] = val
            else:
                env['ALL_PROXY'] = val
                env['all_proxy'] = val
    return env

_proxy_env = _get_proxy_env_dict()


class DifyPluginTool:
    """Dify插件离线打包导入工具核心类"""

    def __init__(self):
        self.work_dir = os.path.join(os.path.expanduser("~"), ".dify-plugin-tool")
        self.export_dir = os.path.join(self.work_dir, "exports")
        self.temp_dir = os.path.join(self.work_dir, "temp")
        self._manifest_cache = None  # 缓存 manifest 数据
        self._config_file = os.path.join(self.work_dir, "config.json")
        self._config = self._load_config()
        self._ensure_dirs()

    def _load_config(self):
        """加载用户配置"""
        default = {"proxy": ""}
        if os.path.exists(self._config_file):
            try:
                with open(self._config_file, 'r', encoding='utf-8') as f:
                    cfg = json.load(f)
                    default.update(cfg)
            except Exception:
                pass
        return default

    def _save_config(self):
        """保存用户配置"""
        with open(self._config_file, 'w', encoding='utf-8') as f:
            json.dump(self._config, f, ensure_ascii=False, indent=2)

    def get_config(self):
        """获取当前配置"""
        return {
            "proxy": self._config.get("proxy", ""),
        }

    def set_proxy(self, proxy_url: str):
        """手动设置代理，清空缓存"""
        self._config["proxy"] = proxy_url.strip()
        self._save_config()
        self._manifest_cache = None
        return {"success": True}

    def _get_requests_proxies(self):
        """获取 requests 库使用的代理配置"""
        manual = self._config.get("proxy", "").strip()
        if manual:
            return {"http": manual, "https": manual}
        return None  # None = 不使用代理，让 requests 自动处理

    def _get_pip_env(self):
        """获取 pip 子进程使用的环境变量"""
        env = os.environ.copy()
        manual = self._config.get("proxy", "").strip()
        if manual:
            env['HTTP_PROXY'] = manual
            env['HTTPS_PROXY'] = manual
            env['http_proxy'] = manual
            env['https_proxy'] = manual
        return env

    def _get_dify_session(self, base_url: str) -> requests.Session:
        """
        获取或创建与 Dify 服务器的 Session（带 Cookie 认证）
        Dify Console API 使用 flask_login + Cookie 认证 + CSRF Token
        """
        key = base_url.rstrip("/")
        if not hasattr(self, '_dify_sessions'):
            self._dify_sessions = {}
        if key not in self._dify_sessions:
            session = requests.Session()
            session.verify = False
            # 继承代理配置
            proxies = self._get_requests_proxies()
            if proxies:
                session.proxies = proxies
            self._dify_sessions[key] = session
        return self._dify_sessions[key]

    def _get_dify_csrf_token(self, base_url: str) -> str:
        """获取登录后保存的 CSRF Token"""
        key = base_url.rstrip("/")
        if hasattr(self, '_dify_csrf_tokens'):
            return self._dify_csrf_tokens.get(key, "")
        return ""

    def _clear_dify_session(self, base_url: str):
        """清除指定服务器的 Session 和 CSRF Token"""
        key = base_url.rstrip("/")
        if hasattr(self, '_dify_sessions') and key in self._dify_sessions:
            del self._dify_sessions[key]
        if hasattr(self, '_dify_csrf_tokens') and key in self._dify_csrf_tokens:
            del self._dify_csrf_tokens[key]

    def _ensure_dirs(self):
        """确保工作目录存在"""
        for d in [self.work_dir, self.export_dir, self.temp_dir]:
            os.makedirs(d, exist_ok=True)

    @staticmethod
    def _get_mirror_host(url: str) -> str:
        """从镜像 URL 提取主机名，用于 --trusted-host"""
        from urllib.parse import urlparse
        return urlparse(url).hostname or ""

    # ==================== Marketplace 相关 ====================

    def _fetch_manifest(self):
        """
        从 Marketplace 获取全部插件 manifest 数据并缓存
        """
        # 原来的缓存永不过期：工具昨天启动，今天还在用昨天签的下载地址。
        # 加 10 分钟 TTL，签名 URL 永远是新的。
        if self._manifest_cache is not None and (time.time() - getattr(self, "_manifest_fetched_at", 0)) < 600:
            return self._manifest_cache

        last_error = ""
        urls = [
            "https://marketplace.dify.ai/api/v1/dist/plugins/manifest.json",
            "https://marketplace-plugin.dify.dev/api/v1/dist/plugins/manifest.json",
        ]

        for url in urls:
            try:
                logger.info(f"正在从 Marketplace 获取插件列表: {url}")
                resp = requests.get(url, timeout=30, headers={
                    'User-Agent': 'DifyPluginTool/1.0'
                }, proxies=self._get_requests_proxies(), verify=False)
                resp.raise_for_status()
                data = resp.json()
                plugins = data.get("plugins", [])
                if len(plugins) > 0:
                    self._manifest_cache = data
                    self._manifest_fetched_at = time.time()
                    plugin_count = data.get("metadata", {}).get("plugin_count", len(plugins))
                    logger.info(f"已获取 {plugin_count} 个插件的信息")
                    return data
                else:
                    last_error = f"{url} 返回空列表"
                    logger.warning(last_error)
            except requests.exceptions.SSLError as e:
                last_error = f"SSL证书错误: {e}（建议在本地管理页面配置代理）"
                logger.error(f"SSL错误 {url}: {e}")
            except requests.exceptions.ConnectionError as e:
                last_error = f"连接失败: {e}（请检查网络或配置代理）"
                logger.error(f"连接错误 {url}: {e}")
            except requests.exceptions.Timeout as e:
                last_error = f"请求超时(30秒): {e}（网络不稳定或需要代理）"
                logger.error(f"超时 {url}: {e}")
            except requests.exceptions.RequestException as e:
                last_error = str(e)
                logger.error(f"请求失败 {url}: {e}")

        logger.error(f"所有 Marketplace 地址均无法访问: {last_error}")
        # 存储最后错误，让 search 接口能返回给前端
        self._manifest_error = last_error
        return None

    def search_marketplace_plugins(self, keyword: str = "", category: str = "", page: int = 1, page_size: int = 50):
        """
        搜索 Marketplace 插件（基于本地缓存的 manifest 数据）
        """
        manifest = self._fetch_manifest()
        if manifest is None:
            error_msg = getattr(self, '_manifest_error', '未知错误')
            return {"success": False, "message": f"无法连接到 Marketplace: {error_msg}"}

        all_plugins = manifest.get("plugins", [])

        # 关键词过滤
        if keyword:
            kw = keyword.lower()
            all_plugins = [p for p in all_plugins
                          if kw in p.get("name", "").lower()
                          or kw in p.get("org", "").lower()
                          or kw in p.get("label", {}).get("en_US", "").lower()
                          or kw in p.get("label", {}).get("zh_Hans", "").lower()
                          or kw in p.get("description", {}).get("en_US", "").lower()
                          or kw in p.get("description", {}).get("zh_Hans", "").lower()]

        # 分类过滤
        if category:
            all_plugins = [p for p in all_plugins
                          if category.lower() in p.get("category", "").lower()
                          or category.lower() in str(p.get("plugin_type", "")).lower()]

        total = len(all_plugins)

        # 分页
        start = (page - 1) * page_size
        end = start + page_size
        page_plugins = all_plugins[start:end]

        plugins = []
        for item in page_plugins:
            label = item.get("label", {})
            description = item.get("description", {})
            plugin_info = {
                "name": item.get("name", ""),
                "label": label,
                "author": item.get("org", ""),
                "description": description,
                "icon": item.get("icon", ""),
                "latest_version": item.get("latest_version", ""),
                "category": item.get("category", ""),
                "plugin_type": item.get("plugin_type", ""),
                "unique_identifier": f"{item.get('org', '')}/{item.get('name', '')}",
                "plugin_unique_identifier": item.get("latest_package_identifier", ""),
                "latest_package_url": item.get("latest_package_url", ""),
                "rating": item.get("rating", 0),
                "install_count": item.get("install_count", 0),
                "created_at": item.get("created_at", ""),
                "updated_at": item.get("updated_at", ""),
            }
            plugins.append(plugin_info)

        return {
            "success": True,
            "data": {
                "plugins": plugins,
                "total": total,
                "page": page,
                "page_size": page_size,
            }
        }

    def get_plugin_versions(self, unique_identifier: str):
        """
        获取插件信息（从 manifest 缓存）
        """
        manifest = self._fetch_manifest()
        if manifest is None:
            return {"success": False, "message": "无法连接到 Marketplace"}

        parts = unique_identifier.split("/")
        if len(parts) < 2:
            return {"success": False, "message": "无效的插件标识符"}

        org = parts[0]
        name = parts[1].split(":")[0] if ":" in parts[1] else parts[1]

        for p in manifest.get("plugins", []):
            if p.get("org") == org and p.get("name") == name:
                return {
                    "success": True,
                    "data": {
                        "name": p.get("name", ""),
                        "author": p.get("org", ""),
                        "latest_version": p.get("latest_version", ""),
                        "latest_package_identifier": p.get("latest_package_identifier", ""),
                        "latest_package_url": p.get("latest_package_url", ""),
                        "label": p.get("label", {}),
                        "description": p.get("description", {}),
                    }
                }

        return {"success": False, "message": "未找到该插件"}

    def _marketplace_pkg_url_candidates(self, author: str, name: str, version: str,
                                        identifier: str = ""):
        # 这些是「入口」，市场服务端每次现场签发新的 R2 预签名链接，
        # 所以不会出现「链接是昨天签的、今天 403 expired」。
        # manifest / 搜索响应里的 latest_package_url 是一次性签名（5 小时），
        # 一旦被缓存就必然过期，禁止再使用。
        from urllib.parse import quote
        candidates = []
        if identifier and "@" in identifier:
            candidates.append(
                f"{MARKETPLACE_BASE_URL}/api/v1/plugins/download-url"
                f"?unique_identifier={quote(identifier, safe='')}"
            )
        candidates.append(
            f"{MARKETPLACE_BASE_URL}/api/v1/plugins/{quote(author, safe='')}/"
            f"{quote(name, safe='')}/{quote(version, safe='')}/download"
        )
        return candidates

    def download_plugin_from_marketplace(self, author: str, name: str, version: str,
                                          package_url: str = "", target_platform: str = "",
                                          identifier: str = ""):
        # 注意：package_url 参数保留只为兼容旧调用，实际不再使用（它是会过期的签名地址）。
        try:
            urls = self._marketplace_pkg_url_candidates(author, name, version, identifier)
            filename = f"{author}-{name}-{version}.difypkg"
            save_path = os.path.join(self.temp_dir, filename)
            errors = []

            for url in urls:
                logger.info(f"下载入口: {url.split('?')[0]}")
                for attempt in range(1, 4):
                    try:
                        resp = requests.get(url, stream=True, timeout=300,
                                            proxies=self._get_requests_proxies(),
                                            verify=False, allow_redirects=True)
                        if resp.status_code != 200:
                            body = ""
                            try:
                                body = resp.text[:300]
                            except Exception:
                                pass
                            logger.error(f"HTTP {resp.status_code}: {body}")
                            errors.append(f"HTTP {resp.status_code} {body}")
                            if resp.status_code in (400, 404):
                                break
                            time.sleep(1.5 * attempt)
                            continue

                        downloaded = 0
                        with open(save_path, "wb") as f:
                            for chunk in resp.iter_content(chunk_size=65536):
                                if chunk:
                                    f.write(chunk)
                                    downloaded += len(chunk)

                        with open(save_path, "rb") as f:
                            magic = f.read(2)
                        if magic != b"PK" or downloaded < 1024:
                            with open(save_path, "rb") as f:
                                head = f.read(200).decode("utf-8", "replace")
                            logger.error(f"返回的不是插件包: {head[:200]}")
                            errors.append(f"非 difypkg: {head[:120]}")
                            break

                        logger.info(f"插件下载完成: {save_path} ({downloaded} bytes)")
                        return {"success": True,
                                "data": {"file_path": save_path,
                                         "filename": filename,
                                         "size": downloaded}}
                    except requests.exceptions.RequestException as e:
                        logger.error(f"下载异常: {e}")
                        errors.append(str(e))
                        time.sleep(1.5 * attempt)

            return {"success": False, "message": "下载插件失败: " + " | ".join(errors[-3:])}

        except Exception as e:
            logger.error(f"下载插件失败: {e}")
            return {"success": False, "message": f"下载插件失败: {str(e)}"}

    # ==================== 插件包解析 ====================

    def parse_difypkg(self, pkg_path: str):
        """
        解析.difypkg文件，提取manifest和依赖信息
        """
        try:
            if not os.path.exists(pkg_path):
                return {"success": False, "message": "插件包文件不存在"}

            with zipfile.ZipFile(pkg_path, 'r') as zf:
                # 读取 manifest.yaml
                manifest_data = None
                requirements_content = None
                pyproject_content = None
                has_wheels = False
                file_list = zf.namelist()

                for name in file_list:
                    if name.endswith("manifest.yaml"):
                        manifest_data = yaml.safe_load(zf.read(name))
                    elif name.endswith("requirements.txt"):
                        requirements_content = zf.read(name).decode('utf-8')
                    elif name.endswith("pyproject.toml"):
                        pyproject_content = zf.read(name).decode('utf-8')
                    elif name.startswith("wheels/") and name.endswith(".whl"):
                        has_wheels = True

                return {
                    "success": True,
                    "data": {
                        "manifest": manifest_data,
                        "requirements": requirements_content,
                        "pyproject": pyproject_content,
                        "has_wheels": has_wheels,
                        "has_requirements": requirements_content is not None,
                        "has_pyproject": pyproject_content is not None,
                        "file_count": len(file_list),
                        "file_list": file_list[:50],  # 限制显示数量
                        "size": os.path.getsize(pkg_path),
                    }
                }
        except Exception as e:
            logger.error(f"解析插件包失败: {e}")
            return {"success": False, "message": f"解析插件包失败: {str(e)}"}

    # ==================== 离线打包 ====================

    def repackage_for_offline(self, pkg_path: str, target_platform: str = "",
                               pip_mirror: str = "https://pypi.org/simple",
                               output_suffix: str = "offline"):
        """
        将插件包重新打包为离线可用版本
        核心逻辑：预下载所有Python依赖为wheel文件并内嵌到包中

        重要：Dify Plugin Daemon 优先使用 pyproject.toml（执行 uv sync），
        其次才用 requirements.txt（执行 uv pip install）。
        因此必须：
        1. 始终从 pyproject.toml 解析完整依赖列表
        2. 始终注入 uv 离线配置到 pyproject.toml
        3. 下载所有依赖（含 pyproject.toml 中声明但 requirements.txt 中缺少的）
        """
        try:
            if not os.path.exists(pkg_path):
                return {"success": False, "message": "插件包文件不存在"}

            # 创建临时工作目录
            with tempfile.TemporaryDirectory() as temp_work:
                extract_dir = os.path.join(temp_work, "extracted")
                os.makedirs(extract_dir)

                # Step 1: 解压.difypkg
                logger.info("Step 1: 解压插件包...")
                with zipfile.ZipFile(pkg_path, 'r') as zf:
                    zf.extractall(extract_dir)

                # Step 2: 检查是否有Python依赖
                requirements_path = None
                pyproject_path = None

                for root, dirs, files in os.walk(extract_dir):
                    for f in files:
                        if f == "requirements.txt":
                            requirements_path = os.path.join(root, f)
                        elif f == "pyproject.toml":
                            pyproject_path = os.path.join(root, f)

                has_deps = requirements_path is not None or pyproject_path is not None

                if not has_deps:
                    logger.info("插件无Python依赖，直接复制...")
                    # 无依赖，直接复制
                    output_filename = self._get_offline_filename(pkg_path, output_suffix)
                    output_path = os.path.join(self.export_dir, output_filename)
                    shutil.copy2(pkg_path, output_path)
                    return {
                        "success": True,
                        "data": {
                            "output_path": output_path,
                            "filename": output_filename,
                            "message": "插件无Python依赖，已直接导出"
                        }
                    }

                # Step 3: 处理 pyproject.toml（始终处理，因为 Daemon 优先使用它）
                if pyproject_path:
                    logger.info("Step 3: 处理 pyproject.toml...")

                    # 3a. 从 pyproject.toml 生成/合并完整的 requirements.txt
                    if requirements_path:
                        # 两个文件都存在：先生成 pyproject 的完整依赖列表，再合并
                        logger.info("  检测到 pyproject.toml 和 requirements.txt 同时存在")
                        logger.info("  从 pyproject.toml 生成完整依赖列表...")
                        result = self._pyproject_to_requirements(pyproject_path, extract_dir)
                        if result["success"]:
                            pyproject_req_path = result["data"]["requirements_path"]
                            # 合并：将 pyproject 的依赖追加到原始 requirements.txt
                            merged_deps = self._merge_requirements(requirements_path, pyproject_req_path)
                            with open(requirements_path, 'w', encoding='utf-8') as f:
                                f.write(merged_deps)
                            # 删除 uv export 生成的临时文件
                            if pyproject_req_path != requirements_path and os.path.exists(pyproject_req_path):
                                os.remove(pyproject_req_path)
                            logger.info("  已合并 pyproject.toml 依赖到 requirements.txt")
                        else:
                            logger.warning(f"  从 pyproject.toml 生成依赖列表失败: {result['message']}")
                            logger.warning("  将仅使用原始 requirements.txt 中的依赖")
                    else:
                        # 只有 pyproject.toml
                        logger.info("  从 pyproject.toml 生成 requirements.txt...")
                        result = self._pyproject_to_requirements(pyproject_path, extract_dir)
                        if result["success"]:
                            requirements_path = result["data"]["requirements_path"]
                        else:
                            return result

                    # 3b. 删除 pyproject.toml，强制 Daemon 使用 requirements.txt
                    # 原因：Daemon 优先使用 pyproject.toml 执行 "uv sync"，但 uv sync 在 no-index
                    # 离线模式下会严格解析所有依赖（包括 dev 依赖），容易因版本不满足而失败。
                    # 删除 pyproject.toml 后，Daemon 回退到使用 requirements.txt 执行
                    # "uv pip install -r requirements.txt"，配合 --no-index --find-links ./wheels
                    # 能正确从本地 wheels 安装。
                    os.remove(pyproject_path)
                    logger.info("  已删除 pyproject.toml，Daemon 将使用 requirements.txt 安装依赖")

                # Step 4: 下载依赖为wheel文件
                logger.info("Step 4: 下载Python依赖...")
                wheels_dir = os.path.join(extract_dir, "wheels")
                os.makedirs(wheels_dir, exist_ok=True)

                result = self._download_wheels(requirements_path, wheels_dir,
                                                target_platform, pip_mirror)
                if not result["success"]:
                    return result

                wheel_count = result["data"]["wheel_count"]

                # Step 5: 修改 requirements.txt 为离线模式
                logger.info("Step 5: 修改 requirements.txt 为离线模式...")
                self._modify_requirements_for_offline(requirements_path)

                # Step 6: 更新 .difyignore / .gitignore
                self._update_ignore_files(extract_dir)

                # Step 7: 重新打包为 .difypkg
                logger.info("Step 7: 重新打包...")
                output_filename = self._get_offline_filename(pkg_path, output_suffix)
                output_path = os.path.join(self.export_dir, output_filename)

                result = self._create_difypkg(extract_dir, output_path)
                if not result["success"]:
                    return result

                return {
                    "success": True,
                    "data": {
                        "output_path": output_path,
                        "filename": output_filename,
                        "wheel_count": wheel_count,
                        "size": os.path.getsize(output_path),
                        "message": f"离线打包完成，包含 {wheel_count} 个wheel依赖"
                    }
                }

        except Exception as e:
            logger.error(f"离线打包失败: {e}")
            import traceback
            traceback.print_exc()
            return {"success": False, "message": f"离线打包失败: {str(e)}"}

    def _pyproject_to_requirements(self, pyproject_path: str, work_dir: str):
        """使用 uv 从 pyproject.toml 生成 requirements.txt"""
        try:
            # 检查 uv 是否可用
            uv_path = shutil.which("uv")
            if not uv_path:
                # 尝试安装 uv
                logger.info("正在安装 uv...")
                subprocess.run([sys.executable, "-m", "pip", "install", "uv", "--break-system-packages"],
                             capture_output=True, timeout=120)

            # 使用 uv export 生成 requirements.txt（输出到临时文件，避免覆盖原始文件）
            temp_req_path = os.path.join(os.path.dirname(pyproject_path), "requirements.from_pyproject.txt")
            result = subprocess.run(
                ["uv", "export", "--frozen=false", "--no-hashes", "--format=requirements.txt",
                 "-o", temp_req_path],
                cwd=os.path.dirname(pyproject_path),
                capture_output=True, text=True, timeout=300
            )

            if result.returncode != 0:
                logger.warning(f"uv export 失败: {result.stderr}")
                # 尝试使用 uv pip compile
                result = subprocess.run(
                    ["uv", "pip", "compile", "pyproject.toml", "-o", temp_req_path],
                    cwd=os.path.dirname(pyproject_path),
                    capture_output=True, text=True, timeout=300
                )

            if os.path.exists(temp_req_path):
                return {"success": True, "data": {"requirements_path": temp_req_path}}
            else:
                return {"success": False, "message": "无法从 pyproject.toml 生成 requirements.txt"}

        except subprocess.TimeoutExpired:
            return {"success": False, "message": "uv export 超时"}
        except Exception as e:
            return {"success": False, "message": f"处理 pyproject.toml 失败: {str(e)}"}

    def _merge_requirements(self, original_req_path: str, pyproject_req_path: str) -> str:
        """合并两个 requirements 文件，去重并保留所有依赖"""
        def parse_packages(req_path):
            """解析 requirements 文件，返回包名集合和行列表"""
            packages = {}  # normalized_name -> line
            with open(req_path, 'r', encoding='utf-8') as f:
                for line in f:
                    stripped = line.strip()
                    if not stripped or stripped.startswith('#') or stripped.startswith('-'):
                        continue
                    # 提取包名（去除版本说明符）
                    match = re.match(r'^([A-Za-z0-9_.-]+)', stripped)
                    if match:
                        pkg_name = match.group(1).lower().replace('-', '_').replace('.', '_')
                        packages[pkg_name] = stripped
            return packages

        original_pkgs = parse_packages(original_req_path)
        pyproject_pkgs = parse_packages(pyproject_req_path)

        # 合并：pyproject 的依赖补充到原始列表中
        new_count = 0
        for pkg_name, line in pyproject_pkgs.items():
            if pkg_name not in original_pkgs:
                original_pkgs[pkg_name] = line
                new_count += 1

        logger.info(f"  合并依赖：原始 {len(original_pkgs) - new_count} 个，新增 {new_count} 个，共 {len(original_pkgs)} 个")

        # 读取原始文件的头部注释和 flags
        header_lines = []
        with open(original_req_path, 'r', encoding='utf-8') as f:
            for line in f:
                stripped = line.strip()
                if stripped.startswith('#') or stripped.startswith('-'):
                    header_lines.append(line)

        # 重建文件
        result_lines = list(header_lines)
        result_lines.append('\n')
        for line in original_pkgs.values():
            result_lines.append(line + '\n')

        return ''.join(result_lines)

    def _inject_uv_config(self, pyproject_path: str):
        """注入 uv 离线配置到 pyproject.toml"""
        try:
            with open(pyproject_path, 'r', encoding='utf-8') as f:
                content = f.read()

            uv_config = """
[tool.uv]
no-index = true
find-links = ["./wheels"]
prerelease = "allow"
"""
            if "[tool.uv]" not in content:
                content += uv_config
            else:
                # 替换已有的 uv 配置
                import re
                pattern = r'\[tool\.uv\][^\[]*'
                content = re.sub(pattern, uv_config.strip(), content)

            with open(pyproject_path, 'w', encoding='utf-8') as f:
                f.write(content)

        except Exception as e:
            logger.warning(f"注入 uv 配置失败: {e}")

    def _download_wheels(self, requirements_path: str, wheels_dir: str,
                          target_platform: str, pip_mirror: str):
        # 交叉下载要点（已核对 pip 源码）：
        #   --only-binary=:all:  带 --platform 时 pip 强制要求
        #   --platform 是精确字符串匹配，不会自动把 manylinux_2_17/2_28_aarch64
        #             算作 manylinux2014_aarch64 的兼容，所以要么多传几个，要么用逗号列多个
        #   --python-version 3.12 与 "312" 等价，这里写成带点的更直观
        #   --abi/--implementation 显式固定 cp312，避免在 PyPy/debug 解释器上取错 tag
        try:
            py_version = os.environ.get("DIFY_TARGET_PYTHON", "3.12")
            abi = "cp" + py_version.replace(".", "")
            mapping = {
                "arm64": "manylinux2014_aarch64",
                "aarch64": "manylinux2014_aarch64",
                "amd64": "manylinux2014_x86_64",
                "x86_64": "manylinux2014_x86_64",
            }
            raw = str(target_platform or "").strip()
            platforms = []
            if raw:
                for part in raw.split(","):
                    part = part.strip()
                    if part:
                        platforms.append(mapping.get(part.lower(), part))
            # pip 的 --platform 是精确字符串匹配：manylinux2014_aarch64 不会
            # 覆盖 manylinux_2_28_aarch64 的 wheel。2026 年起 gevent/pandas 这类
            # 新版本只发布 manylinux_2_28_aarch64，因此必须把 2_17 也映射到 2_28，
            # 否则 pip 会报 "no matching distributions available for your environment"。
            for p in list(platforms):
                extra = {"manylinux2014_aarch64": "manylinux_2_28_aarch64",
                         "manylinux_2_17_aarch64": "manylinux_2_28_aarch64",
                         "manylinux2014_x86_64": "manylinux_2_28_x86_64",
                         "manylinux_2_17_x86_64": "manylinux_2_28_x86_64"}.get(p)
                if extra and extra not in platforms:
                    platforms.append(extra)

            index_url = pip_mirror or "https://pypi.org/simple"
            extra_indexes = []
            # 默认不给主命令加外部索引：pypi.org 在国内机器上往往极慢，
            # 一旦写进主命令，pip 解析每个包都要去 pypi.org 拉索引页，
            # 40 个依赖就会安静地卡上十几分钟（输出是 capture 的，看不到进度）。
            # 需要时用环境变量显式打开：DIFY_EXTRA_INDEX_URL=https://pypi.org/simple
            env_extra = os.environ.get("DIFY_EXTRA_INDEX_URL", "")
            if env_extra and "pypi.org" not in index_url:
                extra_indexes = [u.strip() for u in env_extra.split(",") if u.strip()]
                logger.info("主索引非 PyPI，追加兜底索引: " + ", ".join(extra_indexes))

            cmd = [
                sys.executable, "-m", "pip", "download",
                "-r", requirements_path,
                "-d", wheels_dir,
                "--index-url", index_url,
                "--prefer-binary",
                "--timeout", "120",
                "--retries", "2",
            ]
            for extra in extra_indexes:
                cmd.extend(["--extra-index-url", extra])
            mirror_host = self._get_mirror_host(index_url)
            if mirror_host:
                cmd.extend(["--trusted-host", mirror_host])

            if platforms:
                cmd.extend(["--only-binary=:all:",
                            "--python-version", py_version,
                            "--implementation", "cp",
                            "--abi", abi])
                for p in platforms:
                    cmd.extend(["--platform", p])

            env = self._get_pip_env()
            logger.info("下载依赖命令: " + " ".join(cmd))
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    timeout=1800, env=env)
            if result.returncode == 0:
                wheel_files = [f for f in os.listdir(wheels_dir) if f.endswith(".whl")]
                logger.info(f"依赖下载完成，共 {len(wheel_files)} 个 wheel")
                return {"success": True,
                        "data": {"wheel_count": len(wheel_files), "wheels": wheel_files}}

            logger.error("下载依赖失败(stderr):\n" + (result.stderr or ""))
            logger.error("下载依赖失败(stdout):\n" + (result.stdout or ""))

            # 兜底：pip 在本机平台上解不出目标平台的依赖图时，
            # 让 uv 按目标平台重新解析出确定性清单，再按清单逐个取 wheel。
            locked = self._uv_lock_for_platform(requirements_path, py_version)
            if locked:
                cmd2 = [sys.executable, "-m", "pip", "download", "-r", locked,
                        "-d", wheels_dir, "--index-url", index_url,
                        "--prefer-binary", "--no-deps", "--timeout", "120",
                        "--retries", "2"]
                for extra in extra_indexes:
                    cmd2.extend(["--extra-index-url", extra])
                if mirror_host:
                    cmd2.extend(["--trusted-host", mirror_host])
                if platforms:
                    cmd2.extend(["--only-binary=:all:",
                                 "--python-version", py_version,
                                 "--implementation", "cp",
                                 "--abi", abi])
                    for p in platforms:
                        cmd2.extend(["--platform", p])
                logger.info("兜底命令: " + " ".join(cmd2))
                r2 = subprocess.run(cmd2, capture_output=True, text=True,
                                    timeout=1800, env=env)
                if r2.returncode == 0:
                    wheel_files = [f for f in os.listdir(wheels_dir) if f.endswith(".whl")]
                    logger.info(f"兜底成功，共 {len(wheel_files)} 个 wheel")
                    return {"success": True,
                            "data": {"wheel_count": len(wheel_files), "wheels": wheel_files}}
                logger.error("兜底失败(stderr):\n" + (r2.stderr or ""))
                err = r2.stderr

                # 兜底 1.5：有些依赖只发源码包、从不发 wheel（odfpy 就是典型，
                # 报 "from versions: none"）。纯 Python 的源码包在本机构建成
                # py3-none-any 轮子与架构无关，可以直接放进 arm64 离线包。
                missing = self._parse_missing_pkgs(err)
                if missing:
                    built = self._build_pure_python_wheels(missing, wheels_dir,
                                                           index_url, extra_indexes)
                    if built:
                        cmd_local = list(cmd2) + ["--find-links", wheels_dir]
                        logger.info("用本地构建的轮子重试: " + " ".join(cmd_local))
                        r4 = subprocess.run(cmd_local, capture_output=True, text=True,
                                            timeout=1800, env=env)
                        if r4.returncode == 0:
                            wheel_files = [f for f in os.listdir(wheels_dir) if f.endswith(".whl")]
                            logger.info(f"本地轮子补齐后成功，共 {len(wheel_files)} 个 wheel")
                            return {"success": True,
                                    "data": {"wheel_count": len(wheel_files), "wheels": wheel_files}}
                        logger.error("本地补轮子后仍失败(stderr):\n" + (r4.stderr or ""))
                        err = r4.stderr

                # 兜底 2：只从官方 PyPI 取。镜像同步滞后时用这条
                # （镜像里没有 gevent 26.x / pandas 3.0.x 就是这种）。
                if "pypi.org" not in index_url:
                    cmd3 = list(cmd2)
                    pos = cmd3.index("--index-url")
                    cmd3[pos + 1] = "https://pypi.org/simple"
                    logger.info("兜底命令(PyPI): " + " ".join(cmd3))
                    r3 = subprocess.run(cmd3, capture_output=True, text=True,
                                        timeout=1800, env=env)
                    if r3.returncode == 0:
                        wheel_files = [f for f in os.listdir(wheels_dir) if f.endswith(".whl")]
                        logger.info(f"兜底(PyPI)成功，共 {len(wheel_files)} 个 wheel")
                        return {"success": True,
                                "data": {"wheel_count": len(wheel_files), "wheels": wheel_files}}
                    logger.error("兜底(PyPI)失败(stderr):\n" + (r3.stderr or ""))
                    err = r3.stderr
            else:
                err = result.stderr

            return {"success": False, "message": "下载依赖失败: " + (err or "").strip()}

        except subprocess.TimeoutExpired:
            return {"success": False, "message": "下载依赖超时（30分钟）"}
        except Exception as e:
            return {"success": False, "message": f"下载依赖失败: {str(e)}"}

    def _uv_lock_for_platform(self, requirements_path: str, py_version: str):
        # 用 uv 在目标平台上解析依赖，避免 pip 用本机平台解出互斥版本
        try:
            if not shutil.which("uv"):
                logger.warning("未安装 uv，跳过兜底解析（pip install uv 可启用）")
                return ""
            triple = os.environ.get("DIFY_TARGET_TRIPLE", "aarch64-unknown-linux-gnu")
            out = os.path.join(os.path.dirname(requirements_path), "requirements.locked.txt")
            cmd = ["uv", "pip", "compile", requirements_path,
                   "--python-platform", triple,
                   "--python-version", py_version,
                   "--no-header", "--quiet", "-o", out]
            logger.info("兜底解析命令: " + " ".join(cmd))
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                               env=self._get_pip_env())
            if r.returncode == 0 and os.path.exists(out):
                logger.info(f"uv 解析成功: {out}")
                return out
            logger.warning("uv 解析失败: " + (r.stderr or "")[:500])
            return ""
        except Exception as e:
            logger.warning(f"uv 解析异常: {e}")
            return ""

    def _parse_missing_pkgs(self, text: str):
        """从 pip 报错里抠出「没有可用发行版」的包名（如 odfpy==1.4.1）"""
        names = []
        pattern = (r"(?:No matching distribution found for|"
                   r"Could not find a version that satisfies the requirement)\s+"
                   r"([A-Za-z0-9][A-Za-z0-9_.\-]*"
                   r"(?:\[[A-Za-z0-9_,.\-]+\])?"
                   r"(?:==[A-Za-z0-9_.\-+]+)?)")
        for m in re.finditer(pattern, text or ""):
            spec = m.group(1)
            if spec not in names:
                names.append(spec)
        return names

    def _build_pure_python_wheels(self, specs, wheels_dir: str,
                                   index_url: str, extra_indexes) -> list:
        # 有些依赖（典型：odfpy）只发布源码包、从不发 wheel。
        # --only-binary=:all: 会直接判它「没有可用发行版」（from versions: none），
        # 但其实它是纯 Python：在 x86 上构建出来的 wheel 是 py3-none-any，
        # 与 CPU 架构无关，放进 arm64 离线包完全安全。
        # 这里只接受 none-any 的产物；凡是带平台标签的一律拒绝，避免把 x86 的
        # 二进制轮子塞进 arm64 包。
        built = []
        for spec in specs:
            tmp_dir = tempfile.mkdtemp(prefix="wheelbuild-")
            cmd = [sys.executable, "-m", "pip", "wheel", "--no-deps",
                   "-w", tmp_dir, spec,
                   "--index-url", index_url, "--timeout", "120", "--retries", "2"]
            for extra in extra_indexes:
                cmd.extend(["--extra-index-url", extra])
            logger.info("尝试本地构建纯 Python wheel: " + spec)
            try:
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=900, env=self._get_pip_env())
            except subprocess.TimeoutExpired:
                logger.error(f"构建 {spec} 超时，跳过")
                shutil.rmtree(tmp_dir, ignore_errors=True)
                continue
            if r.returncode != 0:
                logger.error(f"构建 {spec} 失败: " + (r.stderr or "")[-800:])
                shutil.rmtree(tmp_dir, ignore_errors=True)
                continue
            for fn in os.listdir(tmp_dir):
                if not fn.endswith(".whl"):
                    continue
                if "-none-any.whl" not in fn:
                    logger.error(f"拒绝 {fn}：不是纯 Python 轮子，必须在 arm64 上编译")
                    continue
                shutil.copy2(os.path.join(tmp_dir, fn), os.path.join(wheels_dir, fn))
                built.append(fn)
                logger.info(f"已加入本地构建的轮子: {fn}")
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return built

    def _modify_requirements_for_offline(self, requirements_path: str):
        """修改 requirements.txt 为离线模式"""
        try:
            with open(requirements_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()

            # 移除已有的 --index-url 和 --extra-index-url
            filtered = []
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("--index-url") or stripped.startswith("--extra-index-url"):
                    continue
                if stripped.startswith("-i ") or stripped.startswith("--find-links"):
                    continue
                filtered.append(line)

            # 在头部添加离线配置
            offline_header = "--no-index\n--find-links=./wheels/\n"
            new_content = offline_header + "".join(filtered)

            with open(requirements_path, 'w', encoding='utf-8') as f:
                f.write(new_content)

        except Exception as e:
            logger.warning(f"修改 requirements.txt 失败: {e}")

    def _update_ignore_files(self, extract_dir: str):
        """更新 .difyignore 和 .gitignore，确保 wheels/ 不被排除"""
        for ignore_file in [".difyignore", ".gitignore"]:
            ignore_path = os.path.join(extract_dir, ignore_file)
            if os.path.exists(ignore_path):
                with open(ignore_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                # 移除 wheels/ 排除规则
                lines = content.split('\n')
                filtered = [l for l in lines if l.strip() != 'wheels/' and l.strip() != 'wheels']
                with open(ignore_path, 'w', encoding='utf-8') as f:
                    f.write('\n'.join(filtered))

    def _create_difypkg(self, source_dir: str, output_path: str):
        """创建 .difypkg 文件"""
        try:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)

            with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(source_dir):
                    # 排除 __pycache__ 和 .git
                    dirs[:] = [d for d in dirs if d not in ['__pycache__', '.git']]
                    for file in files:
                        file_path = os.path.join(root, file)
                        arcname = os.path.relpath(file_path, source_dir)
                        zf.write(file_path, arcname)

            return {"success": True}
        except Exception as e:
            return {"success": False, "message": f"创建 .difypkg 失败: {str(e)}"}

    def _get_offline_filename(self, original_path: str, suffix: str) -> str:
        """生成离线包文件名"""
        base = os.path.basename(original_path)
        name, ext = os.path.splitext(base)
        return f"{name}-{suffix}{ext}"

    # ==================== Dify 服务器交互 ====================

    def dify_login(self, base_url: str, email: str, password: str):
        """
        通过邮箱密码登录 Dify，获取 access_token、csrf_token 并保存 Session
        Dify Console API 认证需要：
        - Cookie: access_token（身份认证）
        - Cookie: csrf_token（CSRF 防护）
        - Header: X-CSRF-Token（值必须与 csrf_token Cookie 一致）
        """
        try:
            base_url = base_url.rstrip("/")
            login_url = f"{base_url}/console/api/login"

            # 清除旧 Session，创建新的
            self._clear_dify_session(base_url)
            session = self._get_dify_session(base_url)

            # Dify 要求密码字段经过 Base64 编码
            import base64
            encoded_password = base64.b64encode(password.encode("utf-8")).decode("utf-8")

            resp = session.post(login_url, json={
                "email": email,
                "password": encoded_password,
                "remember_me": True,
            }, timeout=15)

            if resp.status_code == 200:
                data = resp.json()
                if data.get("result") == "success":
                    # 收集所有 Cookie 信息
                    access_token = None
                    csrf_token = None
                    cookie_names = []
                    for cookie in session.cookies:
                        cookie_names.append(cookie.name)
                        if cookie.name in ("access_token", "__Host-access_token"):
                            access_token = cookie.value
                        if cookie.name in ("csrf_token", "__Host-csrf_token"):
                            csrf_token = cookie.value

                    logger.info(f"Dify 登录成功，获取到 Cookie: {cookie_names}")
                    logger.info(f"access_token: {'已获取 (' + str(len(access_token)) + '字符)' if access_token else '未获取'}")
                    logger.info(f"csrf_token: {'已获取 (' + str(len(csrf_token)) + '字符)' if csrf_token else '未获取'}")

                    # 保存 CSRF Token 供后续请求使用
                    if csrf_token:
                        if not hasattr(self, '_dify_csrf_tokens'):
                            self._dify_csrf_tokens = {}
                        self._dify_csrf_tokens[base_url] = csrf_token

                    if access_token:
                        return {
                            "success": True,
                            "message": "登录成功",
                            "data": {"access_token": access_token}
                        }
                    else:
                        return {
                            "success": False,
                            "message": f"登录成功但未找到 access_token Cookie。服务器返回的 Cookie: {cookie_names}"
                        }
                else:
                    fail_msg = data.get("data", data.get("message", "未知错误"))
                    return {"success": False, "message": f"登录失败: {fail_msg}"}
            else:
                try:
                    error_data = resp.json()
                    msg = error_data.get("message", error_data.get("msg", resp.text))
                except Exception:
                    msg = resp.text[:200]
                return {"success": False, "message": f"登录失败 (HTTP {resp.status_code}): {msg}"}

        except requests.exceptions.ConnectionError as e:
            logger.error(f"Dify 登录连接失败: {e}")
            return {"success": False, "message": f"无法连接到服务器，请检查地址和端口。错误详情: {str(e)[:200]}"}
        except requests.exceptions.Timeout:
            return {"success": False, "message": "连接超时，请检查服务器是否可达"}
        except Exception as e:
            logger.error(f"Dify 登录异常: {e}")
            return {"success": False, "message": f"登录请求异常: {str(e)}"}

    def test_dify_connection(self, base_url: str, api_key: str = "",
                              auth_type: str = "console"):
        """
        测试Dify服务器连接
        Console API 使用 Cookie 认证 + CSRF Token
        Daemon API 使用 X-API-KEY 认证
        """
        try:
            base_url = base_url.rstrip("/")

            if auth_type == "console":
                # Console API - 使用登录 Session（Cookie 认证 + CSRF Token）
                session = self._get_dify_session(base_url)
                csrf_token = self._get_dify_csrf_token(base_url)
                if not csrf_token:
                    return {"success": False, "message": "请先通过登录获取认证信息（需要 Cookie + CSRF Token）"}
                test_url = f"{base_url}/console/api/workspaces/current/plugin/list"
                params = {"page": 1, "page_size": 1}
                headers = {}
                if csrf_token:
                    headers["X-CSRF-Token"] = csrf_token
                resp = session.get(test_url, params=params, headers=headers, timeout=15)
            elif auth_type == "daemon":
                # Plugin Daemon API - 使用 X-API-KEY
                # 自动推导 Daemon URL（端口 5002）
                daemon_url = self._get_daemon_base_url(base_url)
                headers = {"X-API-KEY": api_key}
                test_url = f"{daemon_url}/plugin/default/management/list"
                params = {"page": 1, "page_size": 1}
                resp = requests.get(test_url, headers=headers, params=params, timeout=15,
                                  verify=False, proxies=self._get_requests_proxies())
            else:
                return {"success": False, "message": "不支持的认证类型"}

            if resp.status_code == 200:
                return {
                    "success": True,
                    "message": "连接成功",
                    "data": resp.json()
                }
            elif resp.status_code == 401:
                if auth_type == "console":
                    return {"success": False, "message": "认证失败，请先通过登录获取 Token（Console API 使用 Cookie 认证）"}
                return {"success": False, "message": "认证失败，请检查 API Key"}
            elif resp.status_code == 404:
                return {"success": False, "message": "接口不存在，请检查服务器地址"}
            else:
                return {"success": False, "message": f"服务器返回错误: {resp.status_code}"}

        except requests.exceptions.ConnectionError as e:
            logger.error(f"Dify 连接测试失败: {e}")
            return {"success": False, "message": f"无法连接到服务器，请检查地址和端口。错误详情: {str(e)[:200]}"}
        except requests.exceptions.Timeout:
            return {"success": False, "message": "连接超时"}
        except Exception as e:
            return {"success": False, "message": f"连接测试失败: {str(e)}"}

    def get_dify_plugins(self, base_url: str, api_key: str, auth_type: str = "console",
                          page: int = 1, page_size: int = 50):
        """
        获取Dify服务器上已安装的插件列表
        """
        try:
            base_url = base_url.rstrip("/")

            if auth_type == "console":
                session = self._get_dify_session(base_url)
                csrf_token = self._get_dify_csrf_token(base_url)
                url = f"{base_url}/console/api/workspaces/current/plugin/list"
                params = {"page": page, "page_size": page_size}
                headers = {}
                if csrf_token:
                    headers["X-CSRF-Token"] = csrf_token
                resp = session.get(url, params=params, headers=headers, timeout=30)
            else:
                headers = {"X-API-KEY": api_key}
                daemon_url = self._get_daemon_base_url(base_url)
                url = f"{daemon_url}/plugin/default/management/list"
                params = {"page": page, "page_size": page_size}
                resp = requests.get(url, headers=headers, params=params, timeout=30, verify=False,
                                  proxies=self._get_requests_proxies())

            resp.raise_for_status()
            result_data = resp.json()
            logger.info(f"插件列表响应: {json.dumps(result_data, ensure_ascii=False)[:1000]}")
            return {"success": True, "data": result_data}

        except Exception as e:
            return {"success": False, "message": f"获取插件列表失败: {str(e)}"}

    def _get_tenant_id_from_console(self, base_url: str) -> Optional[str]:
        """通过 Console API 获取当前用户的 tenant_id"""
        try:
            session = self._get_dify_session(base_url)
            csrf_token = self._get_dify_csrf_token(base_url)

            # 检查 Session 中是否有 Cookie
            cookie_names = [c.name for c in session.cookies]
            logger.info(f"获取 tenant_id 时 Session Cookie: {cookie_names}")
            logger.info(f"CSRF Token: {'有 (' + str(len(csrf_token)) + '字符)' if csrf_token else '无'}")

            headers = {}
            if csrf_token:
                headers["X-CSRF-Token"] = csrf_token

            # Dify 1.13.3 的 /workspaces/current 只支持 POST，不支持 GET
            url = f"{base_url}/console/api/workspaces/current"
            logger.info(f"请求 tenant_id (POST): {url}")
            resp = session.post(url, json={}, headers=headers, timeout=15)
            logger.info(f"响应状态码: {resp.status_code}, 响应内容: {resp.text[:500]}")

            if resp.status_code == 200:
                data = resp.json()
                # tenant_id 在响应的 id 字段中
                tenant_id = data.get("id")
                if tenant_id:
                    logger.info(f"获取到 tenant_id: {tenant_id}")
                    return str(tenant_id)

            # 备用方案：尝试从 account/profile 接口获取
            url2 = f"{base_url}/console/api/account/profile"
            logger.info(f"备用方案请求: {url2}")
            resp2 = session.get(url2, headers=headers, timeout=15)
            logger.info(f"备用方案响应状态码: {resp2.status_code}, 内容: {resp2.text[:500]}")

            if resp2.status_code == 200:
                data2 = resp2.json()
                # 尝试从 profile 中获取 tenant_id
                tenant_id = (data2.get("tenant_id") or
                            data2.get("current_tenant", {}).get("id"))
                if tenant_id:
                    logger.info(f"从 profile 获取到 tenant_id: {tenant_id}")
                    return str(tenant_id)

            return None
        except Exception as e:
            logger.error(f"获取 tenant_id 失败: {e}")
            import traceback
            traceback.print_exc()
            return None

    def _get_daemon_base_url(self, console_base_url: str, daemon_port: int = 5002) -> str:
        """从 Console API URL 推导 Plugin Daemon URL"""
        from urllib.parse import urlparse
        parsed = urlparse(console_base_url)
        host = parsed.hostname or "localhost"
        scheme = parsed.scheme or "http"
        return f"{scheme}://{host}:{daemon_port}"

    def upload_plugin_to_dify(self, base_url: str, api_key: str, pkg_path: str,
                               auth_type: str = "console", verify_signature: bool = False,
                               daemon_key: str = "", daemon_port: int = 5002):
        """
        上传插件包到Dify服务器（混合两步流程）
        第一步：通过 Console API 上传并解码插件包（获取 unique_identifier）
        第二步：直接调用 Plugin Daemon API 安装（绕过 Console API 与 Daemon 之间的参数名兼容性 bug）
        第三步（可选）：如果安装是异步的，轮询任务状态
        """
        try:
            if not os.path.exists(pkg_path):
                return {"success": False, "message": "插件包文件不存在"}

            base_url = base_url.rstrip("/")
            session = self._get_dify_session(base_url)
            csrf_token = self._get_dify_csrf_token(base_url)

            # 检查登录状态
            cookie_names = [c.name for c in session.cookies]
            if not cookie_names:
                return {"success": False, "message": "未登录，请先通过登录获取认证信息"}

            headers = {}
            if csrf_token:
                headers["X-CSRF-Token"] = csrf_token

            logger.info(f"开始上传插件: {os.path.basename(pkg_path)}")
            logger.info(f"Session Cookies: {cookie_names}")
            logger.info(f"CSRF Token: {'有 (' + str(len(csrf_token)) + '字符)' if csrf_token else '无'}")

            # ========== 第一步：通过 Console API 上传并解码 ==========
            upload_url = f"{base_url}/console/api/workspaces/current/plugin/upload/pkg"
            logger.info(f"第一步 - Console API 上传解码: {upload_url}")
            with open(pkg_path, 'rb') as f:
                files = {'pkg': (os.path.basename(pkg_path), f)}
                resp = session.post(upload_url, files=files, headers=headers, timeout=300)

            if resp.status_code != 200:
                logger.error(f"上传解码失败，状态码: {resp.status_code}")
                logger.error(f"响应内容: {resp.text[:2000]}")
                error_msg = ""
                try:
                    error_data = resp.json()
                    error_msg = error_data.get("message", error_data.get("msg", resp.text))
                except Exception:
                    error_msg = resp.text[:500]
                if "bad signature" in error_msg.lower() or "signature" in error_msg.lower():
                    error_msg += (
                        "\n\n⚠️ 需要在目标 Dify 服务器的 .env 中设置：\n"
                        "FORCE_VERIFYING_SIGNATURE=false\n"
                        "ENFORCE_LANGGENIUS_PLUGIN_SIGNATURES=false\n"
                        "然后执行 docker compose down && docker compose up -d"
                    )
                return {"success": False, "message": f"上传解码失败 (HTTP {resp.status_code}): {error_msg}"}

            upload_data = resp.json()
            logger.info(f"上传解码响应: {json.dumps(upload_data, ensure_ascii=False)[:2000]}")

            # ========== 提取 unique_identifier ==========
            unique_identifier = upload_data.get("unique_identifier")

            # 尝试从其他位置提取
            if not unique_identifier:
                unique_identifier = upload_data.get("data", {}).get("unique_identifier") if isinstance(upload_data.get("data"), dict) else None

            # 尝试从 manifest 构造
            if not unique_identifier:
                manifest = upload_data.get("manifest") or (upload_data.get("data", {}).get("manifest") if isinstance(upload_data.get("data"), dict) else {})
                if manifest:
                    author = manifest.get("author", "")
                    name = manifest.get("name", "")
                    version = manifest.get("version", "")
                    if author and name and version:
                        unique_identifier = f"{author}/{name}:{version}"
                        logger.info(f"从 manifest 构造 identifier: {unique_identifier}")

            if not unique_identifier:
                logger.warning(f"无法提取 unique_identifier，完整响应: {json.dumps(upload_data, ensure_ascii=False)[:2000]}")
                return {"success": False, "message": f"上传成功但未返回插件标识符。响应: {json.dumps(upload_data, ensure_ascii=False)[:500]}"}

            # ========== 第二步：直接调用 Plugin Daemon API 安装 ==========
            # 绕过 Console API，因为 Console API 与 Daemon 之间存在参数名兼容性 bug
            # Console API 发送 plugin_unique_identifier（下划线），但 Daemon 期望 PluginUniqueIdentifier（驼峰）
            tenant_id = self._get_tenant_id_from_console(base_url)
            if not tenant_id:
                return {"success": False, "message": "无法获取租户 ID，请确认已登录且账号正常"}

            # 获取 Daemon 连接信息
            daemon_url = self._get_daemon_base_url(base_url, daemon_port)
            # daemon_key 优先使用用户填写的，否则尝试从 Console API 的配置中获取
            if not daemon_key:
                daemon_key = "plugin-api-key"  # Dify 默认值

            daemon_headers = {"X-Api-Key": daemon_key}

            logger.info(f"第二步 - Daemon API 直接安装")
            logger.info(f"  Daemon URL: {daemon_url}")
            logger.info(f"  Tenant ID: {tenant_id}")
            logger.info(f"  Identifier: {unique_identifier}")

            # 2a. 先通过 Daemon 的 decode/from_identifier 验证（使用正确的参数名）
            decode_url = f"{daemon_url}/plugin/{tenant_id}/management/decode/from_identifier"
            logger.info(f"  验证解码: {decode_url}")
            decode_resp = requests.get(
                decode_url,
                params={"PluginUniqueIdentifier": unique_identifier},
                headers=daemon_headers,
                timeout=30,
                verify=False,
                proxies=self._get_requests_proxies()
            )
            logger.info(f"  解码响应状态码: {decode_resp.status_code}")
            logger.info(f"  解码响应内容: {decode_resp.text[:1000]}")

            if decode_resp.status_code != 200:
                error_msg = ""
                try:
                    error_data = decode_resp.json()
                    error_msg = error_data.get("message", decode_resp.text[:500])
                except Exception:
                    error_msg = decode_resp.text[:500]
                return {"success": False, "message": f"Daemon 解码验证失败 (HTTP {decode_resp.status_code}): {error_msg}"}

            # 2b. 调用 Daemon 的 install/identifiers 执行安装
            install_url = f"{daemon_url}/plugin/{tenant_id}/management/install/identifiers"
            logger.info(f"  执行安装: {install_url}")
            install_resp = requests.post(
                install_url,
                json={
                    "plugin_unique_identifiers": [unique_identifier],
                    "source": "package",
                    "metas": [{}]
                },
                headers={**daemon_headers, "Content-Type": "application/json"},
                timeout=300,
                verify=False,
                proxies=self._get_requests_proxies()
            )

            logger.info(f"安装响应状态码: {install_resp.status_code}")
            logger.info(f"安装响应内容: {install_resp.text[:2000]}")

            if install_resp.status_code == 200:
                install_data = install_resp.json()
                logger.info(f"安装响应: {json.dumps(install_data, ensure_ascii=False)[:1000]}")

                # 检查是否需要轮询任务状态
                all_installed = install_data.get("all_installed", True)
                task_id = install_data.get("task_id", "")

                if all_installed:
                    return {"success": True, "message": "插件安装成功", "data": install_data}
                elif task_id:
                    # 异步安装，轮询任务状态
                    logger.info(f"插件安装任务已创建，task_id={task_id}，开始轮询...")
                    poll_result = self._poll_daemon_install_task(daemon_url, tenant_id, task_id, daemon_key, max_wait=120)
                    if poll_result["success"]:
                        return {"success": True, "message": "插件安装成功", "data": poll_result.get("data", install_data)}
                    else:
                        return {"success": False, "message": f"插件安装任务未完成: {poll_result['message']}"}
                else:
                    return {"success": True, "message": "插件安装请求已提交", "data": install_data}
            else:
                error_msg = ""
                try:
                    error_data = install_resp.json()
                    error_msg = error_data.get("message", error_data.get("msg", install_resp.text))
                except Exception:
                    error_msg = install_resp.text[:500]

                diagnosis = self._diagnose_install_error(error_msg, status_code=install_resp.status_code)
                return {"success": False, "message": f"插件安装失败 (HTTP {install_resp.status_code}): {error_msg}\n\n{diagnosis}"}

        except Exception as e:
            logger.error(f"上传插件异常: {e}")
            import traceback
            traceback.print_exc()
            return {"success": False, "message": f"上传插件失败: {str(e)}"}

    def _poll_daemon_install_task(self, daemon_url: str, tenant_id: str, task_id: str,
                                   daemon_key: str, max_wait: int = 120,
                                   poll_interval: int = 3) -> dict:
        """通过 Daemon API 轮询安装任务状态"""
        import time
        daemon_headers = {"X-Api-Key": daemon_key}
        task_url = f"{daemon_url}/plugin/{tenant_id}/management/install/task/{task_id}"
        start_time = time.time()

        while time.time() - start_time < max_wait:
            try:
                resp = requests.get(task_url, headers=daemon_headers, timeout=15,
                                    verify=False, proxies=self._get_requests_proxies())
                if resp.status_code == 200:
                    data = resp.json()
                    # Daemon 任务状态可能在 data.task 或直接在 data 中
                    task = data.get("data", {}).get("task", data.get("task", {}))
                    if not task:
                        task = data.get("data", data)
                    status = task.get("status", "")

                    if status in ("succeeded", "success", "completed"):
                        return {"success": True, "data": data}
                    elif status in ("failed", "error"):
                        error = task.get("error", task.get("message", "未知错误"))
                        return {"success": False, "message": f"安装任务失败: {error}"}
                    logger.info(f"Daemon 安装任务状态: {status}，继续等待...")
                else:
                    logger.warning(f"轮询 Daemon 任务状态失败: HTTP {resp.status_code}")
            except Exception as e:
                logger.warning(f"轮询 Daemon 任务状态异常: {e}")

            time.sleep(poll_interval)

        return {"success": False, "message": f"安装任务超时（等待了 {max_wait} 秒），请稍后在 Dify 中检查插件状态"}

    def _poll_install_task(self, base_url: str, task_id: str, max_wait: int = 120,
                            poll_interval: int = 3) -> dict:
        """轮询安装任务状态"""
        import time
        session = self._get_dify_session(base_url)
        csrf_token = self._get_dify_csrf_token(base_url)
        headers = {}
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token

        task_url = f"{base_url}/console/api/workspaces/current/plugin/tasks/{task_id}"
        start_time = time.time()

        while time.time() - start_time < max_wait:
            try:
                resp = session.get(task_url, headers=headers, timeout=15)
                if resp.status_code == 200:
                    data = resp.json()
                    task = data.get("data", data).get("task", data.get("task", {}))
                    status = task.get("status", "")

                    if status == "succeeded" or status == "success":
                        return {"success": True, "data": data}
                    elif status == "failed" or status == "error":
                        error = task.get("error", task.get("message", "未知错误"))
                        return {"success": False, "message": f"安装任务失败: {error}"}
                    # status == "running" or "pending" → 继续轮询
                    logger.info(f"安装任务状态: {status}，继续等待...")
                else:
                    logger.warning(f"轮询任务状态失败: HTTP {resp.status_code}")
            except Exception as e:
                logger.warning(f"轮询任务状态异常: {e}")

            time.sleep(poll_interval)

        return {"success": False, "message": f"安装任务超时（等待了 {max_wait} 秒），请稍后在 Dify 中检查插件状态"}

    def _diagnose_install_error(self, error_msg: str, status_code: int = 500) -> str:
        """根据错误信息提供诊断建议"""
        error_lower = error_msg.lower()

        if "signature" in error_lower or "bad signature" in error_lower:
            return (
                "🔍 诊断：签名验证失败\n"
                "请在目标 Dify 服务器的 .env 文件中确认以下配置：\n"
                "  FORCE_VERIFYING_SIGNATURE=false\n"
                "  ENFORCE_LANGGENIUS_PLUGIN_SIGNATURES=false\n"
                "然后执行：docker compose down && docker compose up -d\n\n"
                "验证方法：docker compose exec api env | grep -i signature"
            )
        elif "marketplace" in error_lower and "only" in error_lower:
            return (
                "🔍 诊断：服务器配置为仅允许从 Marketplace 安装插件\n"
                "请在目标 Dify 服务器的 .env 文件中检查：\n"
                "  PLUGIN_INSTALLATION_SOURCE=（留空或删除此行）\n"
                "然后执行：docker compose down && docker compose up -d"
            )
        elif "not found" in error_lower or "package" in error_lower:
            return (
                "🔍 诊断：插件包未找到\n"
                "可能原因：上传的包已过期或被清理。请重新上传。\n"
                "建议：上传和安装之间不要间隔太久。"
            )
        elif "decode" in error_lower or "identifier" in error_lower:
            return (
                "🔍 诊断：插件解码失败\n"
                "可能原因：\n"
                "1. 插件包格式不正确或已损坏\n"
                "2. 签名验证仍然启用（检查 ENFORCE_LANGGENIUS_PLUGIN_SIGNATURES）\n"
                "3. Plugin Daemon 内部错误\n\n"
                "排查步骤：\n"
                "1. 在服务器上执行：docker compose logs plugin_daemon --tail=50\n"
                "2. 检查 .env 中 ENFORCE_LANGGENIUS_PLUGIN_SIGNATURES=false\n"
                "3. 确认执行了 docker compose down && docker compose up -d"
            )
        elif status_code == 500:
            return (
                "🔍 诊断：服务器内部错误\n"
                "请在目标 Dify 服务器上执行以下命令排查：\n"
                "  docker compose logs api --tail=30 | grep -i -A5 'error\\|traceback'\n"
                "  docker compose logs plugin_daemon --tail=30 | grep -i -A5 'error\\|warn'\n\n"
                "常见原因：\n"
                "1. Plugin Daemon 与 API 之间的通信异常\n"
                "2. 插件包解码失败（签名验证）\n"
                "3. 数据库连接问题"
            )
        else:
            return (
                "🔍 诊断：未知错误\n"
                "请在目标 Dify 服务器上执行以下命令排查：\n"
                "  docker compose logs api --tail=30\n"
                "  docker compose logs plugin_daemon --tail=30"
            )

    def batch_upload_plugins(self, base_url: str, api_key: str, pkg_paths: list,
                              auth_type: str = "console", verify_signature: bool = False):
        """
        批量上传插件包到Dify服务器
        """
        results = []
        for pkg_path in pkg_paths:
            result = self.upload_plugin_to_dify(base_url, api_key, pkg_path,
                                                 auth_type, verify_signature)
            results.append({
                "file": os.path.basename(pkg_path),
                **result
            })
        return results

    def uninstall_plugin(self, base_url: str, api_key: str, plugin_installation_id: str,
                          auth_type: str = "console"):
        """
        卸载Dify服务器上的插件
        """
        try:
            base_url = base_url.rstrip("/")

            if auth_type == "console":
                session = self._get_dify_session(base_url)
                csrf_token = self._get_dify_csrf_token(base_url)
                url = f"{base_url}/console/api/workspaces/current/plugin/uninstall"
                headers = {}
                if csrf_token:
                    headers["X-CSRF-Token"] = csrf_token
                data = {"plugin_installation_id": plugin_installation_id}
                resp = session.post(url, json=data, headers=headers, timeout=30)
            else:
                headers = {"X-API-KEY": api_key}
                daemon_url = self._get_daemon_base_url(base_url)
                url = f"{daemon_url}/plugin/default/management/uninstall"
                data = {"plugin_installation_id": plugin_installation_id}
                resp = requests.post(url, headers=headers, json=data, timeout=30, verify=False,
                                   proxies=self._get_requests_proxies())

            if resp.status_code == 200:
                return {"success": True, "message": "插件卸载成功"}
            else:
                return {"success": False, "message": f"卸载失败: {resp.text}"}

        except Exception as e:
            return {"success": False, "message": f"卸载插件失败: {str(e)}"}

    # ==================== 工具方法 ====================

    def get_exported_plugins(self):
        """获取已导出的插件列表"""
        plugins = []
        if os.path.exists(self.export_dir):
            for f in os.listdir(self.export_dir):
                if f.endswith(".difypkg"):
                    fpath = os.path.join(self.export_dir, f)
                    plugins.append({
                        "filename": f,
                        "path": fpath,
                        "size": os.path.getsize(fpath),
                        "modified": os.path.getmtime(fpath),
                    })
        plugins.sort(key=lambda x: x["modified"], reverse=True)
        return plugins

    def delete_exported_plugin(self, filename: str):
        """删除已导出的插件"""
        filepath = os.path.join(self.export_dir, filename)
        if os.path.exists(filepath):
            os.remove(filepath)
            return {"success": True, "message": "已删除"}
        return {"success": False, "message": "文件不存在"}

    def open_folder(self, path: str = ""):
        """打开文件夹"""
        folder = path or self.export_dir
        if not os.path.exists(folder):
            os.makedirs(folder, exist_ok=True)
        system = platform.system()
        if system == "Windows":
            os.startfile(folder)
        elif system == "Darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])

    def get_system_info(self):
        """获取系统信息"""
        return {
            "os": platform.system(),
            "os_version": platform.version(),
            "python_version": platform.python_version(),
            "architecture": platform.machine(),
            "work_dir": self.work_dir,
            "export_dir": self.export_dir,
        }

    def check_dependencies(self):
        """检查工具依赖"""
        deps = {
            "python": shutil.which(sys.executable) is not None,
            "pip": shutil.which("pip") is not None or shutil.which(f"{sys.executable} -m pip") is not None,
            "uv": shutil.which("uv") is not None,
        }
        return deps

    def install_dependency(self, name: str):
        """安装缺失的依赖"""
        try:
            if name == "uv":
                # uv 推荐使用官方安装脚本
                if platform.system() == "Windows":
                    cmd = ["powershell", "-ExecutionPolicy", "ByPass", "-Command",
                           "irm https://astral.sh/uv/install.ps1 | iex"]
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                           env=self._get_pip_env())
                else:
                    cmd = ["sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"]
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                           env=self._get_pip_env())
                if result.returncode != 0:
                    # 回退到 pip 安装
                    cmd = [sys.executable, "-m", "pip", "install", "uv",
                           "--break-system-packages", "-i",
                           "https://mirrors.aliyun.com/pypi/simple/",
                           "--trusted-host", "mirrors.aliyun.com"]
                    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                           env=self._get_pip_env())
                return {"success": result.returncode == 0,
                        "message": "安装成功" if result.returncode == 0 else f"安装失败: {result.stderr[-200:]}"}
            else:
                return {"success": False, "message": f"不支持的依赖: {name}"}
        except Exception as e:
            return {"success": False, "message": f"安装异常: {str(e)}"}


# 全局实例
tool_instance = DifyPluginTool()
