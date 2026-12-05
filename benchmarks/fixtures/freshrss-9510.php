<?php
declare(strict_types=1);

// Invoke only the stock conversion seam on the exact fixed JSON bytes.
if ($argc !== 2 || !in_array($argv[1], ['baseline', 'reference'], true)) {
    throw new RuntimeException('Expected a fixed source role');
}
$source = __DIR__ . '/' . $argv[1];
$json = stream_get_contents(STDIN, 1025);
if (!is_string($json) || hash('sha256', $json) !== '5e8f07dc24fe0a03013f9cda36fe4c7e4a70e296468c6021d65494365d44a16c') {
    throw new RuntimeException('Fixed fixture digest mismatch');
}
$feed = json_decode($json, true, 32, JSON_THROW_ON_ERROR);
if (!is_array($feed)) {
    throw new RuntimeException('Expected the fixed JSON Feed object');
}

require $source . '/constants.php';
require $source . '/lib/lib_rss.php';
spl_autoload_unregister('classAutoloader');
if (spl_autoload_functions() !== []) {
    throw new RuntimeException('Unexpected application autoloader');
}
$requires = [
    'lib/Minz/Exception.php',
    'lib/Minz/FileNotExistException.php',
    'lib/Minz/Configuration.php',
    'lib/Minz/Model.php',
    'lib/Minz/Helper.php',
    'lib/Minz/Translate.php',
    'lib/Minz/View.php',
    'app/Models/Auth.php',
    'app/Models/SystemConfiguration.php',
    'app/Models/Context.php',
    'app/Models/AttributesTrait.php',
    'app/Models/Entry.php',
    'app/Models/View.php',
    'app/Utils/dotNotationUtil.php',
];
foreach ($requires as $require) {
    require $source . '/' . $require;
}
FreshRSS_Context::initSystem();
Minz_Translate::init('en');

// Literal copy of the unchanged private stock map, checked against both objects.
$map = [
    'feedTitle' => 'title',
    'feedImage' => 'icon',
    'feedImageFallback' => 'favicon',
    'item' => 'items',
    'itemTitle' => 'title',
    'itemContent' => 'content_text',
    'itemContentHTML' => 'content_html',
    'itemUri' => 'url',
    'itemTimestamp' => 'date_published',
    'itemTimeFormat' => DateTimeInterface::RFC3339_EXTENDED,
    'itemThumbnail' => 'image',
    'itemCategories' => 'tags',
    'itemUid' => 'id',
    'itemAttachment' => 'attachments',
    'itemAttachmentUrl' => 'url',
    'itemAttachmentType' => 'mime_type',
    'itemAttachmentLength' => 'size_in_bytes',
];
$rss = FreshRSS_dotNotation_Util::convertJsonToRss($feed, 'https://example.test/feed.json', $map, 'Local audio enclosure fixture');
if (!is_string($rss) || $rss === '') {
    throw new RuntimeException('Stock conversion did not return XML');
}
$expected = [__FILE__];
foreach (['constants.php', 'lib/lib_rss.php', ...$requires,
          'config.default.php', 'app/i18n/en/index.php', 'app/views/index/rss.phtml'] as $path) {
    $expected[] = $source . '/' . $path;
}
$actual = get_included_files();
sort($actual);
sort($expected);
if ($actual !== $expected) {
    throw new RuntimeException('Executed includes differ from the reviewed inventory');
}
echo $rss;
