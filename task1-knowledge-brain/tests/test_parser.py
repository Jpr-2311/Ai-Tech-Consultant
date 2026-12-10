from ingestion.parser import parse_article

HTML = """
<html><head><title>Help | Site</title></head><body>
<nav>Home | Pricing | Login</nav>
<header>Big banner</header>
<main>
  <h1>Set up payments</h1>
  <p>Open the Admin panel and go to Settings.</p>
  <img src="/img/settings.png" alt="Settings menu" width="800">
  <img src="/img/icon.png" width="16" height="16">
  <img src="data:image/gif;base64,AAAA">
  <h2>Choose a provider</h2>
  <ul><li>Stripe</li><li>PayPal</li></ul>
  <table><tr><th>Plan</th><th>Fee</th></tr><tr><td>Basic</td><td>3%</td></tr></table>
  <p>Click <b>Save</b> when done.</p>
</main>
<footer>Copyright junk</footer>
</body></html>
"""


def article():
    return parse_article(HTML, "https://help.example.com/a/payments")


def test_title_and_noise_removed():
    a = article()
    assert a.title == "Set up payments"
    assert "Pricing" not in a.body_text and "Copyright" not in a.body_text
    assert "banner" not in a.body_text


def test_sections_lists_and_tables_kept():
    a = article()
    assert [s.heading for s in a.sections] == ["Set up payments", "Choose a provider"]
    text = a.body_text
    assert "Stripe" in text and "PayPal" in text
    assert "Plan | Fee" in text and "Basic | 3%" in text


def test_images_resolved_with_context_and_icons_skipped():
    a = article()
    assert len(a.images) == 1
    img = a.images[0]
    assert img.url == "https://help.example.com/img/settings.png"
    assert img.alt == "Settings menu"
    assert img.section == "Set up payments"
    assert "Admin panel" in img.before  # the paragraph it appears in


def test_hash_stable_and_changes_with_content():
    assert article().content_hash == article().content_hash
    other = parse_article(HTML.replace("Stripe", "Razorpay"), "https://help.example.com/a/payments")
    assert other.content_hash != article().content_hash


def test_page_without_main_falls_back_to_body():
    a = parse_article("<html><title>T</title><body><p>Just text here.</p></body></html>", "https://x.com/p")
    assert a.title == "T" and "Just text here." in a.body_text
