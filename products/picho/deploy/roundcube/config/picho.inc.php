<?php
$mailHostname = getenv('PICHO_MAIL_HOSTNAME') ?: '';
$webmailHostname = getenv('PICHO_WEBMAIL_HOSTNAME') ?: '';
$roundcubeKey = getenv('ROUNDCUBEMAIL_DES_KEY') ?: '';

$isValidHostname = static function (string $hostname): bool {
    if ($hostname === '' || strlen($hostname) > 253 || !str_contains($hostname, '.')) {
        return false;
    }
    foreach (explode('.', $hostname) as $label) {
        if (strlen($label) > 63 || !preg_match('/^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$/D', $label)) {
            return false;
        }
    }
    return true;
};

if (strlen($roundcubeKey) !== 24 || hash_equals('replace-this-key-24chars', $roundcubeKey)) {
    throw new RuntimeException('ROUNDCUBEMAIL_DES_KEY must contain exactly 24 random characters');
}
if (!$isValidHostname($mailHostname) || !$isValidHostname($webmailHostname) ||
    str_ends_with(strtolower($mailHostname), '.invalid') ||
    str_ends_with(strtolower($webmailHostname), '.invalid')) {
    throw new RuntimeException('Picho mail and webmail hostnames must be valid configured DNS hostnames');
}

$config['product_name'] = 'Picho Webmail';
$config['support_url'] = '';
$config['enable_installer'] = false;
$config['default_host'] = 'ssl://dovecot';
$config['default_port'] = 993;
$config['smtp_server'] = 'tls://postfix';
$config['smtp_port'] = 587;
$config['smtp_user'] = '%u';
$config['smtp_pass'] = '%p';
$config['smtp_auth_type'] = 'LOGIN';
$config['use_https'] = true;
$config['force_https'] = false;
$config['session_secure'] = true;
$config['session_samesite'] = 'Lax';
$config['des_key'] = $roundcubeKey;
$config['trusted_host_patterns'] = ['^' . preg_quote($webmailHostname, '/') . '$'];
$config['proxy_whitelist'] = ['10.254.240.2'];
$config['plugins'] = ['archive', 'zipdownload'];

$verifiedTlsOptions = [
    'verify_peer' => true,
    'verify_peer_name' => true,
    'allow_self_signed' => false,
    'peer_name' => $mailHostname,
    'SNI_enabled' => true,
];
$config['imap_conn_options'] = ['ssl' => $verifiedTlsOptions];
$config['smtp_conn_options'] = ['ssl' => $verifiedTlsOptions];
