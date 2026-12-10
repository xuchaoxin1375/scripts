<?php

$APP_VERSION = $APP_VERSION ?? 'v2.5.20260306';
// 访问令牌从环境变量读取；未配置时直接拒绝，避免弱默认值。
$access_token = $access_token ?? getenv('ORDERS3_ACCESS_TOKEN');
if (!is_string($access_token) || $access_token === '') {
    http_response_code(500);
    die('ORDERS3_ACCESS_TOKEN is not configured');
}

$CSV_HEADER_CANDIDATES = $CSV_HEADER_CANDIDATES ?? [
    'domain' => ['域名', '网站', '站点', 'domain', 'site'],
    'people' => ['数据采集员', '数据采集人员', '人员', '归属人员', '名字', '姓名', '采集员'],
    'country' => ['国家', '语言', '网站语言', '站点语言', 'lang', 'country'],
    'category' => ['内容', '产品类别', '产品分类', '品类', '类目', '类别', '产品', 'category', 'productcategory'],
    'date' => ['完成日期', '建站日期', '申请日期', '域名申请日期', '日期', '创建日期', '上线日期', '完成时间', '时间', 'date', 'createdate', 'created_at', 'updated_at'],
    'server' => ['服务器', 'server'],
];

$ORDERS3_LOG_CSV_FIELDS = $ORDERS3_LOG_CSV_FIELDS ?? false;
$ORDERS3_CSV_FIELDS_LOG_PATH = $ORDERS3_CSV_FIELDS_LOG_PATH ?? (__DIR__ . '/../orders3_csv_fields.log');
