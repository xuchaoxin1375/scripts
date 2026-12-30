"""只读扫描 WordPress 站点缺失的图片/媒体引用与附件文件，输出统一报告。

扫描布局默认为 ``<root>/*/*/wordpress/wp-config.php``（与 ``precheck_wp_php_runtime.py``
一致），通过本机 WP-CLI（默认 ``wp``）加载各站点 WordPress 后读取数据库元数据，
检查以下来源引用的上传文件是否存在：

- 已发布页面/文章的 Elementor ``_elementor_data``（图片、背景图、HTML/URL 字符串等）；
- 非 Elementor 的已发布文章/页面 ``post_content`` 与特色图（``_thumbnail_id``）；
- 站点 Logo（``site_logo`` / 主题 ``custom_logo``）与站点图标（``site_icon``）；
- 小工具与 ``theme_mods_*`` 选项中出现的上传文件 URL；
- 默认跳过 ``elementor_library`` 模板库（通常含大量导入的旧演示模板），
  需要时加 ``--include-templates``；
- 可选：全部附件元数据 ``_wp_attached_file``（``--include-unused-attachments``）。

缺失文件会尽量在同目录查找同主文件名（含去掉末尾 ``-数字`` 后缀）的其他图片，
填入 ``candidate_files`` / ``candidate_attachment_ids``，便于区分扩展名不一致、
文件名后缀不一致等情况。脚本只读，不修改数据库、文件或缓存。

用法:
    python3 audit_wp_missing_media.py --site example.com
    python3 audit_wp_missing_media.py --root /www/wwwroot --report /tmp/wp_missing_media.tsv
    python3 audit_wp_missing_media.py --user zlj --report /tmp/wp_missing_media.csv
    python3 audit_wp_missing_media.py --site-file /path/to/sites.txt --workers 4
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path("/www/wwwroot")
DEFAULT_WORKERS = 4
MAX_WORKERS = 16
DEFAULT_TIMEOUT = 120.0
START_MARKER = "<<<WP_MEDIA_AUDIT_JSON>>>"
END_MARKER = "<<<END_WP_MEDIA_AUDIT_JSON>>>"
DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
BASE_ISSUE_FIELDS = [
    "issue_type",
    "scope",
    "location",
    "post_id",
    "post_type",
    "post_status",
    "post_title",
    "attachment_id",
    "attachment_file",
    "reference_url",
    "relative_path",
    "candidate_files",
    "candidate_attachment_ids",
    "detail",
]
REPORT_FIELDS = ["user", "domain", *BASE_ISSUE_FIELDS]

PHP_HELPER = r'''<?php
error_reporting(E_ALL & ~E_DEPRECATED & ~E_NOTICE);
ini_set('display_errors', '0');
global $wpdb;

$include_unused = getenv('WP_MEDIA_AUDIT_INCLUDE_UNUSED') === '1';
$include_templates = getenv('WP_MEDIA_AUDIT_INCLUDE_TEMPLATES') === '1';
$template_filter = $include_templates ? '' : " AND p.post_type <> 'elementor_library'";
$image_exts = ['webp', 'png', 'jpg', 'jpeg', 'gif', 'svg', 'avif', 'bmp', 'ico'];
$upload = wp_get_upload_dir();
$basedir = rtrim((string) ($upload['basedir'] ?? ''), '/');
$baseurl = rtrim((string) ($upload['baseurl'] ?? ''), '/');
$issues = [];
$seen_issues = [];
$stats = [
    'elementor_posts' => 0,
    'elementor_refs' => 0,
    'content_posts' => 0,
    'content_refs' => 0,
    'widget_options' => 0,
    'attachments' => 0,
    'issues' => 0,
];

function media_audit_rel_is_safe($rel) {
    foreach (explode('/', str_replace('\\', '/', (string) $rel)) as $part) {
        if ($part === '..') {
            return false;
        }
    }
    return true;
}

function media_audit_abs_candidates($rel, $basedir) {
    $rel = ltrim((string) $rel, '/');
    if ($rel === '' || !media_audit_rel_is_safe($rel)) {
        return [];
    }
    $out = [$basedir . '/' . $rel];
    if (preg_match('~^sites/\d+/~', $rel)) {
        $out[] = $basedir . '/' . preg_replace('~^sites/\d+/~', '', $rel);
    }
    if (defined('WP_CONTENT_DIR')) {
        $out[] = rtrim(WP_CONTENT_DIR, '/') . '/uploads/' . $rel;
    }
    return array_values(array_unique($out));
}

function media_audit_file_exists($rel, $basedir) {
    foreach (media_audit_abs_candidates($rel, $basedir) as $path) {
        if (is_file($path)) {
            return true;
        }
    }
    return false;
}

function media_audit_rel_from_url($url) {
    $url = trim((string) $url);
    if ($url === '') {
        return '';
    }
    $path = parse_url($url, PHP_URL_PATH);
    if (!is_string($path) || $path === '') {
        $path = $url;
    }
    $path = rawurldecode($path);
    $needle = '/wp-content/uploads/';
    $pos = strpos($path, $needle);
    if ($pos === false) {
        return '';
    }
    $rel = ltrim(substr($path, $pos + strlen($needle)), '/');
    if ($rel === '' || !media_audit_rel_is_safe($rel)) {
        return '';
    }
    return $rel;
}

function media_audit_dir_index($dir_abs, $image_exts) {
    static $cache = [];
    if (isset($cache[$dir_abs])) {
        return $cache[$dir_abs];
    }
    $index = ['stems' => [], 'norms' => []];
    $entries = @scandir($dir_abs);
    if (is_array($entries)) {
        foreach ($entries as $name) {
            if ($name === '.' || $name === '..') {
                continue;
            }
            $abs = $dir_abs . '/' . $name;
            if (!is_file($abs)) {
                continue;
            }
            $ext = strtolower((string) pathinfo($name, PATHINFO_EXTENSION));
            if (!in_array($ext, $image_exts, true)) {
                continue;
            }
            $fstem = pathinfo($name, PATHINFO_FILENAME);
            $fnorm = preg_replace('~-\d+$~', '', $fstem);
            $index['stems'][$fstem][] = $name;
            $index['norms'][$fnorm][] = $name;
        }
    }
    $cache[$dir_abs] = $index;
    return $index;
}

function media_audit_candidate_files($rel, $basedir, $image_exts) {
    $rel = ltrim((string) $rel, '/');
    if ($rel === '' || !media_audit_rel_is_safe($rel)) {
        return [];
    }
    $dir_rel = dirname($rel);
    if ($dir_rel === '.' || $dir_rel === '/') {
        $dir_rel = '';
    }
    $dir_abs = $dir_rel === '' ? $basedir : $basedir . '/' . $dir_rel;
    if (!is_dir($dir_abs)) {
        return [];
    }
    $base = basename($rel);
    $stem = pathinfo($base, PATHINFO_FILENAME);
    $norm = preg_replace('~-\d+$~', '', $stem);
    $index = media_audit_dir_index($dir_abs, $image_exts);
    $names = [];
    foreach ($index['stems'][$stem] ?? [] as $name) {
        $names[$name] = true;
    }
    foreach ($index['norms'][$norm] ?? [] as $name) {
        $names[$name] = true;
    }
    foreach ($index['stems'][$norm] ?? [] as $name) {
        $names[$name] = true;
    }
    unset($names[$base]);
    $out = [];
    foreach (array_keys($names) as $name) {
        $out[] = ($dir_rel !== '' ? $dir_rel . '/' : '') . $name;
    }
    sort($out);
    return $out;
}

$att_files = [];
$file_to_id = [];
$att_rows = $wpdb->get_results(
    "SELECT pm.post_id, pm.meta_value AS file FROM {$wpdb->postmeta} pm "
    . "INNER JOIN {$wpdb->posts} p ON p.ID = pm.post_id "
    . "WHERE p.post_type = 'attachment' AND pm.meta_key = '_wp_attached_file'"
);
if (is_array($att_rows)) {
    foreach ($att_rows as $row) {
        $file = ltrim((string) $row->file, '/');
        if ($file === '') {
            continue;
        }
        $att_files[(string) $row->post_id] = $file;
        if (!isset($file_to_id[$file])) {
            $file_to_id[$file] = (string) $row->post_id;
        }
    }
}
$stats['attachments'] = count($att_files);

$add_issue = function ($type, $scope, $post, $att_id, $att_file, $url, $rel, $location, $detail) use (&$issues, &$seen_issues, &$stats, $basedir, $file_to_id, $image_exts) {
    $cands = $rel !== '' ? media_audit_candidate_files($rel, $basedir, $image_exts) : [];
    $cand_ids = [];
    foreach ($cands as $cand) {
        if (isset($file_to_id[$cand])) {
            $cand_ids[] = $file_to_id[$cand];
        }
    }
    $row = [
        'issue_type' => (string) $type,
        'scope' => (string) $scope,
        'location' => (string) $location,
        'post_id' => $post ? (string) ($post->ID ?? '') : '',
        'post_type' => $post ? (string) ($post->post_type ?? '') : '',
        'post_status' => $post ? (string) ($post->post_status ?? '') : '',
        'post_title' => $post ? (string) ($post->post_title ?? '') : '',
        'attachment_id' => (string) $att_id,
        'attachment_file' => (string) $att_file,
        'reference_url' => (string) $url,
        'relative_path' => (string) $rel,
        'candidate_files' => implode(';', $cands),
        'candidate_attachment_ids' => implode(';', array_values(array_unique($cand_ids))),
        'detail' => (string) $detail,
    ];
    $key = implode('|', [$type, $row['post_id'], $scope, $location, $row['relative_path'], $row['attachment_id']]);
    if (isset($seen_issues[$key])) {
        return;
    }
    $seen_issues[$key] = true;
    $issues[] = $row;
    $stats['issues']++;
};

function media_audit_extract_rel_paths($text) {
    $text = str_replace('\\/', '/', (string) $text);
    $out = [];
    $pattern = '~/wp-content/uploads/[^"\'\s\)<]+?\.(?:webp|png|jpe?g|gif|svg|avif|bmp|ico)(?:\?[^"\'\s\)<]*)?~i';
    if (preg_match_all($pattern, $text, $matches)) {
        foreach ($matches[0] as $url) {
            $rel = media_audit_rel_from_url($url);
            if ($rel !== '') {
                $out[$rel] = $url;
            }
        }
    }
    return $out;
}

$walk_elementor = function ($value, $path, &$refs) use (&$walk_elementor) {
    if (is_array($value)) {
        if (isset($value['url']) && is_string($value['url']) && strpos($value['url'], 'wp-content/uploads/') !== false) {
            $att_id = '';
            if (isset($value['id']) && (is_int($value['id']) || is_string($value['id']))) {
                $att_id = (string) $value['id'];
            }
            $refs[] = ['url' => $value['url'], 'attachment_id' => $att_id, 'location' => $path . '.url'];
        }
        foreach ($value as $key => $child) {
            if ($key === 'url' && is_string($child)) {
                continue;
            }
            $next = is_int($key) ? $path . '[' . $key . ']' : ($path === '' ? (string) $key : $path . '.' . (string) $key);
            $walk_elementor($child, $next, $refs);
        }
        return;
    }
    if (is_string($value) && strpos($value, 'wp-content/uploads/') !== false) {
        $rels = media_audit_extract_rel_paths($value);
        foreach ($rels as $url) {
            $refs[] = ['url' => $url, 'attachment_id' => '', 'location' => $path];
        }
    }
};

$elementor_rows = $wpdb->get_results(
    "SELECT p.ID, p.post_type, p.post_status, p.post_title, pm.meta_value AS data "
    . "FROM {$wpdb->postmeta} pm INNER JOIN {$wpdb->posts} p ON p.ID = pm.post_id "
    . "WHERE pm.meta_key = '_elementor_data' AND p.post_status = 'publish' "
    . "AND p.post_type NOT IN ('revision', 'attachment')" . $template_filter
);
if (is_array($elementor_rows)) {
    foreach ($elementor_rows as $post) {
        $stats['elementor_posts']++;
        $raw = (string) $post->data;
        $data = is_serialized($raw) ? maybe_unserialize($raw) : json_decode($raw, true);
        if (!is_array($data)) {
            continue;
        }
        $refs = [];
        $walk_elementor($data, '', $refs);
        $by_rel = [];
        foreach ($refs as $ref) {
            $url = (string) ($ref['url'] ?? '');
            $rel = media_audit_rel_from_url($url);
            if ($rel === '') {
                continue;
            }
            $stats['elementor_refs']++;
            if (!isset($by_rel[$rel])) {
                $by_rel[$rel] = $ref;
            } elseif (($by_rel[$rel]['attachment_id'] ?? '') === '' && ($ref['attachment_id'] ?? '') !== '') {
                $by_rel[$rel] = $ref;
            }
        }
        foreach ($by_rel as $rel => $ref) {
            $url = (string) $ref['url'];
            $att_id = (string) ($ref['attachment_id'] ?? '');
            if ($att_id === '' && isset($file_to_id[$rel])) {
                $att_id = $file_to_id[$rel];
            }
            $att_file = ($att_id !== '' && isset($att_files[$att_id])) ? $att_files[$att_id] : '';
            $url_exists = media_audit_file_exists($rel, $basedir);
            $location = '_elementor_data' . (string) ($ref['location'] ?? '');
            if (!$url_exists) {
                $detail = 'Elementor published content references missing upload file';
                if ($att_file !== '' && !media_audit_file_exists($att_file, $basedir)) {
                    $detail .= '; attachment metadata file missing';
                } elseif ($att_id !== '') {
                    $detail .= '; attachment id=' . $att_id . ' metadata=' . ($att_file !== '' ? $att_file : 'missing');
                }
                $add_issue('elementor_missing_file', 'elementor', $post, $att_id, $att_file, $url, $rel, $location, $detail);
            } elseif ($att_id !== '' && $att_file !== '' && !media_audit_file_exists($att_file, $basedir)) {
                $add_issue(
                    'elementor_attachment_missing',
                    'elementor',
                    $post,
                    $att_id,
                    $att_file,
                    $url,
                    $rel,
                    $location,
                    'Elementor URL file exists but attachment metadata file is missing'
                );
            }
        }
    }
}

$content_rows = $wpdb->get_results(
    "SELECT p.ID, p.post_type, p.post_status, p.post_title, p.post_content FROM {$wpdb->posts} p "
    . "WHERE p.post_status = 'publish' AND p.post_type NOT IN ('revision', 'attachment') "
    . "AND NOT EXISTS (SELECT 1 FROM {$wpdb->postmeta} pm WHERE pm.post_id = p.ID AND pm.meta_key = '_elementor_data') "
    . "AND p.post_content LIKE '%wp-content/uploads/%'" . $template_filter
);
if (is_array($content_rows)) {
    foreach ($content_rows as $post) {
        $stats['content_posts']++;
        $refs = media_audit_extract_rel_paths((string) $post->post_content);
        foreach ($refs as $url) {
            $rel = media_audit_rel_from_url($url);
            if ($rel === '') {
                continue;
            }
            $stats['content_refs']++;
            if (media_audit_file_exists($rel, $basedir)) {
                continue;
            }
            $att_id = $file_to_id[$rel] ?? '';
            $att_file = $att_id !== '' && isset($att_files[$att_id]) ? $att_files[$att_id] : '';
            $add_issue('content_missing_file', 'post_content', $post, $att_id, $att_file, $url, $rel, 'post_content', 'Published post content references missing upload file');
        }
    }
}

$widget_rows = $wpdb->get_results(
    "SELECT option_name, option_value FROM {$wpdb->options} "
    . "WHERE option_name LIKE 'widget_%' OR option_name LIKE 'theme_mods_%'"
);
if (is_array($widget_rows)) {
    foreach ($widget_rows as $option) {
        $value = (string) $option->option_value;
        if (strpos(str_replace('\\/', '/', $value), 'wp-content/uploads/') === false) {
            continue;
        }
        $stats['widget_options']++;
        $refs = media_audit_extract_rel_paths($value);
        foreach ($refs as $url) {
            $rel = media_audit_rel_from_url($url);
            if ($rel === '') {
                continue;
            }
            if (media_audit_file_exists($rel, $basedir)) {
                continue;
            }
            $att_id = $file_to_id[$rel] ?? '';
            $att_file = $att_id !== '' && isset($att_files[$att_id]) ? $att_files[$att_id] : '';
            $add_issue('widget_missing_file', 'widget', null, $att_id, $att_file, $url, $rel, (string) $option->option_name, 'Widget or theme option references missing upload file');
        }
    }
}

$logo_locations = [];
$site_logo_id = (int) get_option('site_logo');
if ($site_logo_id > 0) {
    $logo_locations[$site_logo_id][] = 'site_logo';
}
$custom_logo_id = (int) get_theme_mod('custom_logo');
if ($custom_logo_id > 0) {
    $logo_locations[$custom_logo_id][] = 'custom_logo';
}
foreach ($logo_locations as $att_id => $locations) {
    $att_id = (string) $att_id;
    $att_file = isset($att_files[$att_id]) ? $att_files[$att_id] : ltrim((string) get_post_meta((int) $att_id, '_wp_attached_file', true), '/');
    if ($att_file !== '' && media_audit_file_exists($att_file, $basedir)) {
        continue;
    }
    $url = wp_get_attachment_url((int) $att_id);
    if (!$url && $att_file !== '') {
        $url = $baseurl . '/' . $att_file;
    }
    $detail = 'Active site logo attachment file is missing';
    if ($att_file === '') {
        $detail .= '; attachment record or metadata missing';
    }
    $add_issue('site_logo_missing', 'site_logo', null, $att_id, $att_file, (string) $url, $att_file, implode(';', $locations), $detail);
}

$site_icon_id = (int) get_option('site_icon');
if ($site_icon_id > 0) {
    $att_id = (string) $site_icon_id;
    $att_file = isset($att_files[$att_id]) ? $att_files[$att_id] : ltrim((string) get_post_meta($site_icon_id, '_wp_attached_file', true), '/');
    if ($att_file === '' || !media_audit_file_exists($att_file, $basedir)) {
        $url = wp_get_attachment_url($site_icon_id);
        $add_issue('site_icon_missing', 'site_icon', null, $att_id, $att_file, (string) $url, $att_file, 'site_icon', 'Active site icon attachment file is missing');
    }
}

$thumb_rows = $wpdb->get_results(
    "SELECT p.ID, p.post_type, p.post_status, p.post_title, pm.meta_value AS tid "
    . "FROM {$wpdb->posts} p INNER JOIN {$wpdb->postmeta} pm ON pm.post_id = p.ID AND pm.meta_key = '_thumbnail_id' "
    . "WHERE p.post_status = 'publish' AND p.post_type NOT IN ('revision', 'attachment')" . $template_filter
);
if (is_array($thumb_rows)) {
    foreach ($thumb_rows as $post) {
        $att_id = (string) $post->tid;
        if (!ctype_digit($att_id) || (int) $att_id <= 0) {
            continue;
        }
        $att_file = isset($att_files[$att_id]) ? $att_files[$att_id] : ltrim((string) get_post_meta((int) $att_id, '_wp_attached_file', true), '/');
        if ($att_file !== '' && media_audit_file_exists($att_file, $basedir)) {
            continue;
        }
        $url = wp_get_attachment_url((int) $att_id);
        $add_issue('featured_image_missing', 'featured_image', $post, $att_id, $att_file, (string) $url, $att_file, '_thumbnail_id', 'Featured image attachment file is missing');
    }
}

if ($include_unused) {
    foreach ($att_files as $att_id => $att_file) {
        if (media_audit_file_exists($att_file, $basedir)) {
            continue;
        }
        $url = wp_get_attachment_url((int) $att_id);
        if (!$url) {
            $url = $baseurl . '/' . $att_file;
        }
        $add_issue('attachment_missing_file', 'attachment', null, (string) $att_id, $att_file, (string) $url, $att_file, 'attachment', 'Attachment metadata points to missing file');
    }
}

$payload = [
    'ok' => true,
    'stats' => $stats,
    'issues' => $issues,
    'basedir' => $basedir,
    'baseurl' => $baseurl,
];
echo "\n" . '<<<WP_MEDIA_AUDIT_JSON>>>' . "\n"
    . wp_json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE)
    . "\n" . '<<<END_WP_MEDIA_AUDIT_JSON>>>' . "\n";
'''


@dataclass(frozen=True)
class SiteInfo:
    """一个 WordPress 站点目录与所属域名。"""

    root: Path
    user: str
    domain: str


@dataclass
class SiteResult:
    """单个站点的只读审计结果。"""

    site: SiteInfo
    issues: list[dict[str, str]] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    error: str = ""


def log(message: str) -> None:
    """向 stderr 输出带时间戳的进度信息。"""
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", file=sys.stderr, flush=True)


def discover_sites(root: Path) -> list[SiteInfo]:
    """按 <root>/*/*/wordpress/wp-config.php 布局枚举站点。"""
    sites: list[SiteInfo] = []
    if not root.is_dir():
        return sites
    for config_path in sorted(root.glob("*/*/wordpress/wp-config.php")):
        site_root = config_path.parent
        domain = site_root.parent.name
        if not DOMAIN_RE.fullmatch(domain):
            continue
        user = site_root.parent.parent.name
        sites.append(SiteInfo(root=site_root, user=user, domain=domain))
    return sites


def load_site_file(path: Path | None) -> set[str]:
    """读取站点域名清单文件，每行一个域名，忽略空行与 # 注释。"""
    domains: set[str] = set()
    if path is None:
        return domains
    if not path.is_file():
        raise ValueError(f"站点清单不存在: {path}")
    for lineno, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not DOMAIN_RE.fullmatch(line):
            raise ValueError(f"站点清单第 {lineno} 行域名无效: {line!r}")
        domains.add(line.lower())
    return domains


def parse_helper_output(stdout: str) -> dict[str, Any]:
    """从 WP-CLI 输出中解析带标记的 JSON 载荷。"""
    start = stdout.find(START_MARKER)
    if start == -1:
        raise ValueError("WP-CLI 输出缺少结果起始标记")
    start += len(START_MARKER)
    end = stdout.find(END_MARKER, start)
    if end == -1:
        raise ValueError("WP-CLI 输出缺少结果结束标记")
    raw = stdout[start:end].strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"WP-CLI 输出 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError("WP-CLI 输出 JSON 不是对象")
    if not isinstance(data.get("issues"), list):
        raise TypeError("WP-CLI 输出缺少 issues 数组")
    return data


def normalize_issue(site: SiteInfo, raw: dict[str, Any]) -> dict[str, str]:
    """把 PHP 返回的问题字典转换为固定列顺序的字符串行。"""
    row = {"user": site.user, "domain": site.domain}
    for key in BASE_ISSUE_FIELDS:
        value = raw.get(key, "")
        row[key] = "" if value is None else str(value)
    return row


def build_wp_cli_command(
    site: SiteInfo, wp_cli: str, helper_path: Path
) -> list[str]:
    """构造调用 WP-CLI 执行只读 PHP 审计脚本的命令。"""
    command = [wp_cli]
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
        command.append("--allow-root")
    command.extend(
        [
            f"--path={site.root}",
            "--skip-themes",
            "--skip-plugins",
            "eval-file",
            str(helper_path),
        ]
    )
    return command


def run_site_audit(
    site: SiteInfo,
    *,
    wp_cli: str,
    timeout: float,
    helper_path: Path,
    include_unused: bool = False,
    include_templates: bool = False,
) -> SiteResult:
    """对单个站点运行只读 WP-CLI 审计并返回问题列表。"""
    command = build_wp_cli_command(site, wp_cli, helper_path)
    env = os.environ.copy()
    env["WP_MEDIA_AUDIT_INCLUDE_UNUSED"] = "1" if include_unused else "0"
    env["WP_MEDIA_AUDIT_INCLUDE_TEMPLATES"] = "1" if include_templates else "0"
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
    except FileNotFoundError:
        return SiteResult(site=site, error=f"找不到 WP-CLI: {wp_cli}")
    except subprocess.TimeoutExpired:
        return SiteResult(site=site, error=f"WP-CLI 执行超时（{timeout:g}s）")
    except OSError as exc:
        return SiteResult(site=site, error=f"启动 WP-CLI 失败: {exc}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        detail = " ".join(detail.split())[:300]
        return SiteResult(
            site=site,
            error=f"WP-CLI 退出码 {completed.returncode}" + (f": {detail}" if detail else ""),
        )
    try:
        payload = parse_helper_output(completed.stdout)
    except (ValueError, TypeError) as exc:
        return SiteResult(site=site, error=str(exc))
    issues = [
        normalize_issue(site, item)
        for item in payload.get("issues", [])
        if isinstance(item, dict)
    ]
    raw_stats = payload.get("stats", {})
    stats: dict[str, int] = {}
    if isinstance(raw_stats, dict):
        for key, value in raw_stats.items():
            try:
                stats[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
    return SiteResult(site=site, issues=issues, stats=stats)


def report_format_for(path: Path) -> str:
    """按报告文件后缀确定输出格式：csv、jsonl 或 tsv。"""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix in (".json", ".jsonl"):
        return "jsonl"
    return "tsv"


def write_report(path: Path, rows: list[dict[str, str]]) -> None:
    """写出统一问题报告，全部文本显式 UTF-8。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = report_format_for(path)
    if fmt == "jsonl":
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return
    encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
    delimiter = "," if fmt == "csv" else "\t"
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=REPORT_FIELDS, delimiter=delimiter, lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in REPORT_FIELDS})


def positive_int(text: str) -> int:
    """argparse 校验：1-16 的并发数。"""
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("需要正整数") from exc
    if value < 1 or value > MAX_WORKERS:
        raise argparse.ArgumentTypeError(f"并发数必须在 1-{MAX_WORKERS} 之间")
    return value


def positive_float(text: str) -> float:
    """argparse 校验：正数秒数。"""
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("需要正数") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("需要大于 0 的数值")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数并给出可复制示例。"""
    parser = argparse.ArgumentParser(
        description=(
            "只读扫描 WordPress 站点缺失的图片/媒体引用与附件文件，统一输出 TSV/CSV/JSONL 报告。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python3 audit_wp_missing_media.py --site example.com\n"
            "  python3 audit_wp_missing_media.py --root /www/wwwroot --report /tmp/wp_missing_media.tsv\n"
            "  python3 audit_wp_missing_media.py --user zlj --report /tmp/wp_missing_media.csv\n"
            "  python3 audit_wp_missing_media.py --site-file sites.txt --workers 4 --timeout 120\n"
            "  python3 audit_wp_missing_media.py --include-unused-attachments --report /tmp/all_media.tsv\n"
            "  python3 audit_wp_missing_media.py --include-templates --report /tmp/templates.tsv\n"
            "\n扫描内容（仅只读，不写数据库/文件/缓存）:\n"
            "  已发布 Elementor 数据（默认不含 elementor_library 模板库）、非 Elementor 文章正文、\n"
            "  特色图、站点 Logo/图标、小工具及 theme_mods 选项中的上传文件引用。\n"
            "  报告按全部站点问题统一输出，含缺失路径、候选同主名文件及候选附件 ID。\n"
            "\n退出码: 0 扫描完成；1 存在站点失败（或启用 --fail-on-issues 且发现问题）；2 参数或输入错误。\n"
            "输出: 指定 --report 时按后缀写 .csv/.jsonl/.tsv，否则仅在终端输出汇总。\n"
            "依赖: Python 3.10+ 与 WP-CLI（默认命令 wp），无需 Python 第三方库。\n"
        ),
    )
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="站点根目录（默认: /www/wwwroot）")
    parser.add_argument("--site", action="append", default=[], help="只扫描指定域名，可重复")
    parser.add_argument("--site-file", help="站点域名清单文件，每行一个域名")
    parser.add_argument("--user", action="append", default=[], help="只扫描指定用户目录下的站点，可重复")
    parser.add_argument(
        "--report",
        help="输出统一报告路径（.tsv/.csv/.jsonl 按后缀选择格式）",
    )
    parser.add_argument("--wp-cli", default="wp", help="WP-CLI 可执行文件（默认: wp）")
    parser.add_argument(
        "--workers",
        type=positive_int,
        default=DEFAULT_WORKERS,
        help=f"并发扫描站点数（1-{MAX_WORKERS}，默认 {DEFAULT_WORKERS}）",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT,
        help=f"单站点 WP-CLI 超时秒数（默认 {DEFAULT_TIMEOUT:g}）",
    )
    parser.add_argument(
        "--include-unused-attachments",
        action="store_true",
        help="同时报告所有附件元数据缺失文件（含未被已发布内容引用的媒体）",
    )
    parser.add_argument(
        "--include-templates",
        action="store_true",
        help="同时扫描 Elementor 库模板（elementor_library）；默认跳过以减少导入模板噪音",
    )
    parser.add_argument(
        "--fail-on-issues",
        action="store_true",
        help="发现问题时返回退出码 1（默认扫描完成即返回 0，站点失败仍返回 1）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """入口函数：发现站点、并发只读审计并输出统一报告。"""
    args = parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        log(f"错误: 站点根目录不存在: {root}")
        return 2
    try:
        site_file_domains = load_site_file(Path(args.site_file)) if args.site_file else set()
    except ValueError as exc:
        log(f"错误: {exc}")
        return 2
    sites = discover_sites(root)
    if not sites:
        log(f"未在 {root} 找到布局为 */*/wordpress 的站点")
        return 1
    site_filter = {name.lower() for name in args.site} | site_file_domains
    user_filter = set(args.user)
    selected = [
        site
        for site in sites
        if not (site_filter or user_filter)
        or site.domain.lower() in site_filter
        or site.user in user_filter
    ]
    missing_requested = sorted(site_filter - {site.domain.lower() for site in sites})
    if missing_requested:
        log(f"警告: 以下指定站点未找到: {', '.join(missing_requested)}")
    if not selected:
        log("错误: 没有匹配的站点")
        return 2

    started = time.monotonic()
    log(
        f"开始扫描 WordPress 缺失媒体：站点={len(selected)}，并发={args.workers}，"
        f"单站超时={args.timeout:g}s，WP-CLI={args.wp_cli}"
    )
    helper_path: Path | None = None
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".php", delete=False, newline="\n"
    ) as tmp:
        tmp.write(PHP_HELPER)
        helper_path = Path(tmp.name)
    try:
        results: dict[int, SiteResult] = {}

        def handle_completed(index: int, result: SiteResult) -> None:
            results[index] = result
            site = result.site
            prefix = f"[{len(results)}/{len(selected)}] {site.user}/{site.domain}"
            if result.error:
                log(f"{prefix} 失败: {result.error}")
                return
            if result.issues:
                counts = Counter(item["issue_type"] for item in result.issues)
                detail = ", ".join(f"{key}={counts[key]}" for key in sorted(counts))
                log(f"{prefix} 问题={len(result.issues)} ({detail})")
            else:
                log(f"{prefix} ok")

        if args.workers == 1 or len(selected) == 1:
            for index, site in enumerate(selected):
                result = run_site_audit(
                    site,
                    wp_cli=args.wp_cli,
                    timeout=args.timeout,
                    helper_path=helper_path,
                    include_unused=args.include_unused_attachments,
                    include_templates=args.include_templates,
                )
                handle_completed(index, result)
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = {
                    pool.submit(
                        run_site_audit,
                        site,
                        wp_cli=args.wp_cli,
                        timeout=args.timeout,
                        helper_path=helper_path,
                        include_unused=args.include_unused_attachments,
                        include_templates=args.include_templates,
                    ): index
                    for index, site in enumerate(selected)
                }
                for future in as_completed(futures):
                    index = futures[future]
                    try:
                        result = future.result()
                    except Exception as exc:  # noqa: BLE001 - 单站点异常不终止整批扫描
                        result = SiteResult(
                            site=selected[index],
                            error=f"扫描异常: {type(exc).__name__}: {exc}",
                        )
                    handle_completed(index, result)
    finally:
        if helper_path is not None:
            try:
                helper_path.unlink(missing_ok=True)
            except OSError:
                pass

    ordered = [results[index] for index in range(len(selected))]
    report_rows: list[dict[str, str]] = []
    failed: list[str] = []
    issues_by_type: Counter[str] = Counter()
    sites_with_issues = 0
    issue_count = 0
    for result in ordered:
        if result.error:
            failed.append(f"{result.site.user}/{result.site.domain}: {result.error}")
            report_rows.append(
                {
                    "user": result.site.user,
                    "domain": result.site.domain,
                    "issue_type": "site_error",
                    "scope": "site",
                    "detail": result.error,
                }
            )
            continue
        if result.issues:
            sites_with_issues += 1
            issue_count += len(result.issues)
            issues_by_type.update(item["issue_type"] for item in result.issues)
        report_rows.extend(result.issues)

    if args.report:
        try:
            write_report(Path(args.report), report_rows)
        except OSError as exc:
            log(f"写入报告失败: {exc}")
            return 1

    elapsed = time.monotonic() - started
    print(
        f"完成: 扫描站点={len(selected)} 成功={len(selected) - len(failed)} 失败={len(failed)} "
        f"有问题站点={sites_with_issues} 问题条目={issue_count} 耗时={elapsed:.1f}s"
    )
    if issues_by_type:
        print(
            "问题类型: "
            + ", ".join(f"{key}={issues_by_type[key]}" for key in sorted(issues_by_type))
        )
    if args.report:
        print(f"报告: {args.report}（{len(report_rows)} 行，含 site_error）")
    if failed:
        print("失败站点:")
        for item in failed:
            print(f"- {item}")
        return 1
    if args.fail_on_issues and issue_count:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
