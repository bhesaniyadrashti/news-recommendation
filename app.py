from flask import Flask, render_template, request, jsonify
from gnews import GNews
import pandas as pd
import requests
import os
import logging
import json
import re
from html import unescape
from datetime import datetime, timedelta
import time
import requests
from bs4 import BeautifulSoup
from flask import render_template_string
from urllib.parse import urlparse

try:
    from newspaper import Article
except ImportError:
    Article = None

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# =============================
# CONFIGURATION
# =============================
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY") or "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"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

google_news = GNews(language='en', country='IN', period='7d', max_results=10)

# =============================
# IMPROVED FAKE NEWS DETECTION KEYWORDS
# =============================
SENSATIONAL_WORDS = {
    "extreme": ["shocking", "unbelievable", "miracle", "won't believe", "exposed", "secret"],
    "urgency": ["breaking", "alert", "urgent", "must see", "immediately", "now"],
    "conspiracy": ["conspiracy", "cover up", "they don't want you to know", "hidden truth"],
    "clickbait": ["click here", "you won't believe", "doctors hate", "this one trick"]
}

CREDIBLE_INDICATORS = [
    "according to", "sources say", "officials", "statement", "confirmed", 
    "research shows", "study", "data", "report", "investigation", "analysis",
    "expert", "scientist", "researcher", "professor"
]

UNRELIABLE_PATTERNS = [
    r"(?i)fake\s+(?:news|video|claims)",
    r"(?i)satire|parody",
    r"(?i)allegedly|reportedly",
    r"(?i)unconfirmed|unverified",
    r"(?i)rumor|hearsay"
]

# =============================
# HELPERS
# =============================
def call_openrouter_json(prompt, model="openrouter/anthropic/claude-3.5-sonnet", timeout=20):
    """Enhanced API call with better error handling"""
    if not OPENROUTER_API_KEY:
        logging.error("OPENROUTER_API_KEY not set.")
        return None

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 500
    }

    try:
        resp = requests.post(OPENROUTER_URL, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        
        if isinstance(text, dict):
            return text
        
        text_clean = unescape(text).strip()
        json_match = re.search(r'\{.*\}', text_clean, flags=re.DOTALL)
        json_text = json_match.group(0) if json_match else text_clean
        return json.loads(json_text)
    except Exception as e:
        logging.warning(f"OpenRouter call failed: {e}")
        return None


def calculate_sensationality_score(text):
    """Improved sensationality detection"""
    txt = text.lower()
    score = 0.0
    
    # Check for extreme sensational words
    extreme_count = sum(1 for word in SENSATIONAL_WORDS["extreme"] if word in txt)
    score += min(extreme_count * 0.15, 0.4)
    
    # Check urgency markers
    urgency_count = sum(1 for word in SENSATIONAL_WORDS["urgency"] if word in txt)
    score += min(urgency_count * 0.1, 0.3)
    
    # Check conspiracy language
    conspiracy_count = sum(1 for word in SENSATIONAL_WORDS["conspiracy"] if word in txt)
    score += min(conspiracy_count * 0.2, 0.5)
    
    # Check clickbait
    clickbait_count = sum(1 for word in SENSATIONAL_WORDS["clickbait"] if word in txt)
    score += min(clickbait_count * 0.15, 0.4)
    
    # Check punctuation abuse
    exclamations = txt.count('!')
    if exclamations > 2:
        score += 0.15
    
    # Check ALL CAPS abuse
    caps_words = len(re.findall(r'\b[A-Z]{2,}\b', text))
    if caps_words > 3:
        score += 0.1
    
    return min(score, 1.0)


def calculate_credibility_indicators(text):
    """Check for credible sources and language"""
    txt = text.lower()
    credibility_score = 0.0
    
    # Check credible indicators
    credible_count = sum(1 for indicator in CREDIBLE_INDICATORS if indicator in txt)
    credibility_score += min(credible_count * 0.15, 0.5)
    
    # Check unreliable patterns
    unreliable_count = sum(1 for pattern in UNRELIABLE_PATTERNS if re.search(pattern, txt))
    credibility_score -= min(unreliable_count * 0.2, 0.4)
    
    # Check for citations (URLs, quotes)
    if re.search(r'https?://', text) or '"' in text:
        credibility_score += 0.15
    
    # Check text length (longer = more detailed = potentially more credible)
    words = len(text.split())
    if words > 100:
        credibility_score += 0.1
    elif words < 20:
        credibility_score -= 0.15
    
    return max(0.0, min(credibility_score, 1.0))


def find_similar_news(text):
    """Search for similar legitimate news and return normalized articles"""
    try:
        snippet = text.strip()[:120]
        news_results = google_news.get_news(snippet)
        articles = []
        if news_results and isinstance(news_results, list):
            for a in news_results[:4]:
                # gnews result keys vary: try common ones
                title = a.get('title') or a.get('headline') or ''
                url = a.get('url') or a.get('link') or (a.get('source') or {}).get('url') or ''
                # fallback: sometimes object is string
                if not title and isinstance(a, str):
                    title = a[:80]
                if url:
                    articles.append({'title': title or url, 'url': url})
        return (len(articles) > 0, articles)
    except Exception as e:
        logging.warning(f"GNews search error: {e}")
        return False, []


def compute_enhanced_credibility_score(text):
    """Combined scoring for better accuracy"""
    sensationality = calculate_sensationality_score(text)
    credibility = calculate_credibility_indicators(text)
    similar_found, articles = find_similar_news(text)
    
    # Weighted calculation
    base_score = (credibility * 0.5) + ((1 - sensationality) * 0.5)
    
    if similar_found:
        base_score = min(base_score * 0.95 + 0.15, 1.0)  # Strong boost for found sources
    else:
        base_score = base_score * 0.9  # Slight penalty if no supporting news
    
    # Final score 0-10
    final_score = round(base_score * 10, 2)
    
    return final_score, similar_found, articles


def determine_verdict(score):
    """Determine verdict based on score"""
    if score >= 7.0:
        return "✓ LIKELY TRUE", "badge-true"
    elif score >= 4.5:
        return "⚠️ MIXED/UNCERTAIN", "badge-mixed"
    else:
        return "✗ LIKELY FAKE", "badge-fake"


<<<<<<< HEAD
# def get_top10_news():
#     """Return today's top 10 news as list of {title, description, url}"""
#     try:
#         top = google_news.get_top_news()
#         # normalize and keep useful keys
#         df_top = pd.DataFrame(top)[['title', 'description', 'url']].dropna().head(10)
#         return df_top.to_dict('records')
#     except Exception as e:
#         logging.warning(f"Error fetching top10: {e}")
#         return []
=======

>>>>>>> a9211821bfbd2416ed04f5c270a11fc08ed45e32


# =============================
# ROUTES
# =============================
@app.route('/')
def home():
    try:
        top_news = google_news.get_top_news()
        df = pd.DataFrame(top_news)[['title', 'description', 'url']].dropna().head(10)
    except Exception as e:
        logging.warning(f"Error loading top news: {e}")
        df = pd.DataFrame([{'title': 'Test News', 'description': 'Sample description.', 'url': 'https://example.com'}])
    
<<<<<<< HEAD
    # top10 = get_top10_news()
=======
>>>>>>> a9211821bfbd2416ed04f5c270a11fc08ed45e32
    return render_template('index.html', news=df.to_dict('records'), query="Top Latest News")


@app.route('/search', methods=['POST'])
def search():
    query = request.form.get('query', '').strip()
    return get_news_by_topic(query)


@app.route('/topic/<category>')
def topic(category):
    return get_news_by_topic(category)


def get_news_by_topic(topic):
    """Fetch news by topic - NO Top 10 mixed in (search results only)."""
    if not topic:
        return render_template('index.html', news=[], query="Search", message="Please enter a search term.")
    
    try:
        news_results = google_news.get_news(topic)
        df = pd.DataFrame(news_results)[['title', 'description', 'url']].dropna().head(10)
    except Exception as e:
        logging.warning(f"GNews error: {e}")
        df = pd.DataFrame()
    
    if df.empty:
        return render_template('index.html', news=[], query=topic, message=f"No news found for '{topic}'.")
    
<<<<<<< HEAD
    # ONLY show search results, NOT today's top10
=======
    # Show search results
>>>>>>> a9211821bfbd2416ed04f5c270a11fc08ed45e32
    return render_template('index.html', news=df.to_dict('records'), query=topic.title())


@app.route('/latest')
def latest():
    # simple alias that shows the same home view (top/latest news)
    return home()


@app.route('/detect_fake', methods=['POST'])
def detect_fake():
    """Enhanced fake news detection endpoint"""
    data = request.get_json() or {}
    text = data.get('text', '').strip()
    
    if not text or len(text) < 10:
        return jsonify({
            "result": "<span class='result-badge badge-mixed'>⚠️ Input Too Short</span>\nPlease enter at least 10 characters for accurate analysis.",
            "related_articles": []
        })
    
    # Pre-fetch similar articles (so we can always return them as reasons)
    similar_found, similar_articles = find_similar_news(text)
    
    # Try AI-powered detection first
    prompt = (
        "You are a fake news detector. Analyze this news text for credibility.\n\n"
        "Return ONLY a valid JSON object with these exact fields:\n"
        "- score: number between 0-10 (0=definitely fake, 10=definitely true)\n"
        "- verdict: string ('True', 'Mixed', or 'Fake')\n"
        "- reasons: array of 2-3 brief reasons\n\n"
        f"Text to analyze:\n{text}\n\n"
        "IMPORTANT: Return ONLY valid JSON, no other text.\n"
        'Example: {\"score\": 7.5, \"verdict\": \"True\", \"reasons\": [\"Credible sources cited\", \"Logical structure\"]}'
    )
    
    ai_result = call_openrouter_json(prompt)
    
    if ai_result and isinstance(ai_result, dict) and "score" in ai_result:
        try:
            ai_score = float(ai_result.get("score", 5))
            ai_score = max(0, min(10, ai_score))  # Clamp to 0-10
            ai_verdict = ai_result.get("verdict", "Mixed")
            ai_reasons = ai_result.get("reasons", [])
            # If AI returned related articles include them (expect list of {title,url})
            ai_articles = ai_result.get("related_articles") or ai_result.get("articles") or []
            if isinstance(ai_reasons, str):
                ai_reasons = [r.strip() for r in re.split(r'[\n•\-,]+', ai_reasons) if r.strip()]
            if isinstance(ai_articles, dict):
                ai_articles = [ai_articles]
            # prefer AI-provided articles, otherwise use pre-fetched similar_articles
            related = ai_articles if ai_articles else similar_articles
            
            verdict_text, badge_class = determine_verdict(ai_score)
            
            result_html = f"<span class='result-badge {badge_class}'>{verdict_text}</span>\n"
            result_html += f"<strong>Credibility Score: {ai_score}/10</strong>\n\n"
            result_html += "<strong>Key Findings:</strong>\n"
            for reason in ai_reasons[:3]:
                if reason and len(reason) > 2:
                    result_html += f"• {reason}\n"
            
            return jsonify({"result": result_html, "related_articles": related})
        except Exception as e:
            logging.warning(f"AI parsing error: {e}")
    
    # Fallback: Use heuristic scoring
    score, found, articles = compute_enhanced_credibility_score(text)
    # prefer articles returned by compute_enhanced_credibility_score, else pre-fetched
    related = articles if articles else similar_articles
    verdict_text, badge_class = determine_verdict(score)
    
    result_html = f"<span class='result-badge {badge_class}'>{verdict_text}</span>\n"
    result_html += f"<strong>Credibility Score: {score}/10</strong>\n\n"
    result_html += "<strong>Analysis Breakdown:</strong>\n"
    
    # Build reasons
    sensationality = calculate_sensationality_score(text)
    credibility = calculate_credibility_indicators(text)
    
    if found or similar_found:
        result_html += "✓ Similar credible news sources found\n"
    else:
        result_html += "⚠️ No supporting sources found online\n"
    
    if sensationality > 0.6:
        result_html += "⚠️ Highly sensational language detected\n"
    else:
        result_html += "✓ Balanced language tone\n"
    
    if credibility > 0.5:
        result_html += "✓ Contains credible indicators (sources, data, etc.)\n"
    else:
        result_html += "⚠️ Lacks credible sources or evidence\n"
    
    if sensationality < 0.3 and credibility > 0.5 and (found or similar_found):
        result_html += "\n💡 Overall: This appears to be legitimate news."
    elif sensationality > 0.7 or (credibility < 0.3 and not (found or similar_found)):
        result_html += "\n💡 Overall: This may contain false or misleading information."
    else:
        result_html += "\n💡 Overall: This content is mixed and requires further verification."
    
    return jsonify({"result": result_html, "related_articles": related})


def extract_article_text(url, tries=3, timeout=15):
    """Robust article extraction using multiple strategies."""
    
    headers_list = [
        {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'},
        {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'},
        {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'},
    ]
    
    for attempt in range(tries):
        try:
            headers = headers_list[attempt % len(headers_list)]
            headers.update({
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'DNT': '1',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1'
            })
            
            logging.info(f"Extraction attempt {attempt+1} for {url}")
            resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding or 'utf-8'
            
            soup = BeautifulSoup(resp.text, "html.parser")
            
            # Remove unwanted elements
            for elem in soup(["script", "style", "nav", "footer", "aside", "noscript", "ads"]):
                elem.decompose()
            
            # Strategy 1: Try <article> tag
            article_tag = soup.find("article")
            if article_tag:
                paras = [p.get_text(strip=True) for p in article_tag.find_all("p")]
                text = "\n\n".join([p for p in paras if len(p) > 10])
                if len(text.split()) > 80:
                    logging.info(f"✓ Extracted {len(text.split())} words via <article> tag")
                    return text
            
            # Strategy 2: Try <main> tag
            main_tag = soup.find("main")
            if main_tag:
                paras = [p.get_text(strip=True) for p in main_tag.find_all("p")]
                text = "\n\n".join([p for p in paras if len(p) > 10])
                if len(text.split()) > 80:
                    logging.info(f"✓ Extracted {len(text.split())} words via <main> tag")
                    return text
            
            # Strategy 3: Find div with role="main"
            main_role = soup.find("div", {"role": "main"})
            if main_role:
                paras = [p.get_text(strip=True) for p in main_role.find_all("p")]
                text = "\n\n".join([p for p in paras if len(p) > 10])
                if len(text.split()) > 80:
                    logging.info(f"✓ Extracted {len(text.split())} words via role=main")
                    return text
            
            # Strategy 4: Find container divs (common in news sites)
            container_classes = ['content', 'article-content', 'post-content', 'entry-content', 'story-body', 'article-body', 'body-text']
            for cls in container_classes:
                container = soup.find("div", class_=lambda x: x and cls in x.lower())
                if container:
                    paras = [p.get_text(strip=True) for p in container.find_all("p")]
                    text = "\n\n".join([p for p in paras if len(p) > 10])
                    if len(text.split()) > 80:
                        logging.info(f"✓ Extracted {len(text.split())} words via container class")
                        return text
            
            # Strategy 5: Find largest div with paragraphs
            best_text = ""
            best_len = 0
            for div in soup.find_all("div"):
                # Only consider divs with multiple paragraphs
                ps = div.find_all("p", recursive=False)
                if len(ps) < 2:
                    continue
                txt = "\n\n".join([p.get_text(strip=True) for p in ps if len(p.get_text(strip=True)) > 10])
                txt_len = len(txt.split())
                if txt_len > best_len:
                    best_len = txt_len
                    best_text = txt
            
            if best_len > 80:
                logging.info(f"✓ Extracted {best_len} words via largest container div")
                return best_text
            
            # Strategy 6: All paragraphs as last resort
            all_ps = [p.get_text(strip=True) for p in soup.find_all("p") if len(p.get_text(strip=True)) > 15]
            if all_ps:
                all_text = "\n\n".join(all_ps)
                if len(all_text.split()) > 80:
                    logging.info(f"✓ Extracted {len(all_text.split())} words via all paragraphs")
                    return all_text
        
        except Exception as e:
            logging.warning(f"Extraction attempt {attempt+1} failed: {e}")
        
        if attempt < tries - 1:
            time.sleep(1.5)
    
    logging.error(f"✗ All extraction strategies failed for {url}")
    return ""


@app.route('/reader')
def reader_view():
    """Reader view: show cleaned article content and allow Summarize."""
    url = request.args.get("url", "").strip()
    if not url:
        return "Missing url parameter", 400

    # Try to fetch page for title/top image and cleaned article text
    title = ""
    top_image = ""
    article_text = ""
    
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }
        resp = requests.get(url, headers=headers, timeout=12)
        resp.raise_for_status()
        page = resp.text
        soup_full = BeautifulSoup(page, "html.parser")
        
        # Extract title
        title_tag = soup_full.find("title")
        title = title_tag.get_text(strip=True) if title_tag else ""
        
        # Extract top image
        img = soup_full.find("meta", property="og:image") or soup_full.find("meta", attrs={"name":"og:image"})
        top_image = img.get("content") if img and img.get("content") else ""
    except Exception as e:
        logging.warning(f"Reader: metadata fetch failed for {url}: {e}")

    # Use existing extractor to get article_text
    article_text = extract_article_text(url)

    # If no article text extracted, show error
    if not article_text or len(article_text.split()) < 40:
        return f"""
        <!doctype html>
        <html>
          <head>
            <meta charset="utf-8"/>
            <meta name="viewport" content="width=device-width,initial-scale=1"/>
            <title>Reader View</title>
            <link rel="stylesheet" href="{url_for('static', filename='style.css')}">
            <style>
              body{{ background: linear-gradient(135deg, #f8fafc, #eef2ff); }}
              .error-container{{ max-width: 600px; margin: 100px auto; padding: 40px; text-align: center; background: white; border-radius: 12px; box-shadow: 0 8px 32px rgba(31, 38, 135, 0.08); }}
              .error-title{{ font-size: 1.8rem; color: #dc2626; margin-bottom: 12px; }}
              .error-text{{ color: #6b7280; margin-bottom: 24px; }}
              .btn{{ display: inline-block; padding: 10px 20px; background: linear-gradient(135deg, #6366f1, #8b5cf6); color: white; text-decoration: none; border-radius: 10px; }}
            </style>
          </head>
          <body>
            <div class="error-container">
              <div class="error-title">⚠️ Could Not Load Article</div>
              <p class="error-text">The website may be blocking automatic access or the page content could not be extracted.</p>
              <a href="{url}" target="_blank" class="btn">Open Original Article →</a>
            </div>
          </body>
        </html>
        """, 200

    # Build reader page HTML
    reader_template = """
    <!doctype html>
    <html>
      <head>
        <meta charset="utf-8"/>
        <meta name="viewport" content="width=device-width,initial-scale=1"/>
        <title>{{title or 'Reader View'}}</title>
        <link rel="stylesheet" href="{{ url_for('static', filename='style.css') }}">
        <style>
          body{background:linear-gradient(180deg,#eef2ff, #f8fafc)}
          .reader-wrap{max-width:900px;margin:28px auto;padding:32px;background:#fff;border-radius:16px;box-shadow:0 20px 60px rgba(15,23,42,0.08)}
          .meta{display:flex;gap:18px;align-items:flex-start;margin-bottom:28px;padding-bottom:20px;border-bottom:1px solid #e2e8f0}
          .topimg{width:140px;height:100px;object-fit:cover;border-radius:10px;flex-shrink:0}
          h1{font-size:1.45rem;margin:0 0 8px;line-height:1.4}
          .url{color:#6b7280;font-size:0.9rem;word-break:break-all}
          .actions{margin:20px 0;display:flex;gap:10px;flex-wrap:wrap}
          .btn{display:inline-flex;align-items:center;gap:6px;padding:10px 16px;border-radius:10px;border:none;cursor:pointer;text-decoration:none;font-weight:600;transition:all 0.3s ease}
          .btn-secondary{background:linear-gradient(135deg,#06b6d4,#0ea5e9);color:#fff}
          .btn-secondary:hover{transform:translateY(-2px);box-shadow:0 8px 20px rgba(6,182,212,0.2)}
          .btn-outline{background:transparent;color:#6366f1;border:1.5px solid #6366f1}
          .btn-outline:hover{background:#6366f1;color:#fff}
          .content{margin-top:20px;line-height:1.8;color:#111827;font-size:0.95rem}
          .content p{margin-bottom:14px}
          .summary-box{margin-top:20px;padding:18px;border-radius:12px;background:#f8fafc;border:1px solid #e6eefc;display:none}
          .summary-box.show{display:block}
          .summary-title{font-weight:700;margin-bottom:12px;color:#0f172a}
          .summary-text{line-height:1.7;margin-bottom:14px}
          .points-list{margin-top:14px}
          .points-list li{margin-bottom:8px;padding-left:8px;border-left:2px solid #6366f1}
        </style>
      </head>
      <body>
        <div class="reader-wrap">
          <div class="meta">
            {% if top_image %}
            <img class="topimg" src="{{top_image}}" alt="article"/>
            {% endif %}
            <div>
              <h1>{{title or 'Article'}}</h1>
              <div class="url">{{url}}</div>
            </div>
          </div>

          <div class="actions">
            <button id="summBtn" class="btn btn-secondary">📄 Summarize (AI)</button>
            <a href="{{url}}" target="_blank" rel="noopener" class="btn btn-outline">🔗 Open Original</a>
          </div>

          <div class="content" id="readerContent">
            {% for para in article_text.split('\n\n') %}
              {% if para.strip() %}
              <p>{{ para }}</p>
              {% endif %}
            {% endfor %}
          </div>

          <div id="summaryBox" class="summary-box"></div>
        </div>

        <script>
          const articleText = {{ article_text|tojson }};
          const summBtn = document.getElementById('summBtn');
          const summBox = document.getElementById('summaryBox');
          
          summBtn.addEventListener('click', async function(){
            summBtn.disabled = true;
            summBtn.textContent = '⏳ Summarizing…';
            summBox.classList.add('show');
            summBox.innerHTML = '<div class="summary-text">🔄 AI is reading and summarizing the article...</div>';

            try {
              const res = await fetch('/summarize', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ article_text: articleText })
              });
              const data = await res.json();
              if (data.error) {
                summBox.innerHTML = '<div class="summary-text" style="color:#dc2626">⚠️ ' + (data.error||'Summary failed') + '</div>';
              } else {
                let html = '<div class="summary-title">📄 AI Summary</div><div class="summary-text">' + (data.summary||'') + '</div>';
                if (data.points && data.points.length) {
                  html += '<div class="summary-title" style="margin-top:14px">📌 Main Points</div><ul class="points-list">';
                  data.points.forEach(p => html += '<li>' + p + '</li>');
                  html += '</ul>';
                }
                summBox.innerHTML = html;
              }
            } catch(err) {
              summBox.innerHTML = '<div class="summary-text" style="color:#dc2626">❌ Summarization request failed.</div>';
            } finally {
              summBtn.disabled = false;
              summBtn.textContent = '📄 Summarize (AI)';
            }
          });
        </script>
      </body>
    </html>
    """
    return render_template_string(reader_template, title=title, url=url, top_image=top_image, article_text=article_text)


@app.route('/summarize', methods=['POST'])
def summarize_article():
    """Summarize using provided article_text or fall back to fetching by URL."""
    data = request.get_json() or {}
    article_text = data.get('article_text') or ""
    url = (data.get('url') or "").strip()

    if not article_text:
        if url:
            article_text = extract_article_text(url)

    if not article_text or len(article_text.split()) < 40:
        logging.warning("Summarize: no sufficient article_text")
        return jsonify({"error": "Could not fetch full article text. Try opening the article in Reader View first."}), 400

    snippet = article_text[:22000]
    prompt = (
        "You are an expert news summarizer. Read the FULL ARTICLE TEXT below and return ONLY valid JSON:\n"
        "- summary : 4-6 sentence detailed summary (who, what, where, when, why, outcome)\n"
        "- points  : array of 4-6 concise main takeaways (10-25 words each)\n\n"
        f"ARTICLE_TEXT:\n{snippet}\n\n"
        "Return only JSON. Example: {\"summary\":\"...\",\"points\":[\"...\",\"...\"]}"
    )

    ai_resp = call_openrouter_json(prompt)
    
    # handle AI response shapes
    if isinstance(ai_resp, dict):
        if ai_resp.get("summary"):
            summary = str(ai_resp.get("summary")).strip()
            points = ai_resp.get("points") or ai_resp.get("bullets") or []
            if isinstance(points, str):
                points = [p.strip() for p in re.split(r'[\n•\-]+', points) if p.strip()]
            return jsonify({"summary": summary, "points": points[:6]})
        
        raw = ai_resp.get("raw") if "raw" in ai_resp else None
        if raw and isinstance(raw, str):
            m = re.search(r'(\{[\s\S]*\})', raw)
            if m:
                try:
                    parsed = json.loads(m.group(1))
                    if parsed.get("summary"):
                        pts = parsed.get("points") or parsed.get("bullets") or []
                        if isinstance(pts, str):
                            pts = [p.strip() for p in re.split(r'[\n•\-]+', pts) if p.strip()]
                        return jsonify({"summary": parsed.get("summary",""), "points": pts[:6]})
                except Exception:
                    pass

    # Heuristic fallback summarization
    try:
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', article_text) if len(s.strip()) > 20]
        summary = " ".join(sentences[:5]).strip()
        points = [s for s in sentences[5:12] if len(s) < 160][:6]
        if not summary:
            summary = article_text[:400] + "..."
        return jsonify({"summary": summary, "points": points})
    except Exception as e:
        logging.error(f"Summarize fallback error: {e}")
        return jsonify({"error": "Unexpected summarization error."}), 500

if __name__ == '__main__':
    app.run(debug=True)
