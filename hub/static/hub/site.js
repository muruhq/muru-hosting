// A site's page: confirm the actions that change what visitors get, follow
// the site's log and events as they happen, and keep the part of the page
// that changes up to date.

(function () {
  "use strict";

  var live = document.getElementById("live");
  var parts = live ? live.querySelectorAll("[data-live]") : [];
  var feed = document.getElementById("feed");

  // A form with data-confirm asks before it is sent. The listener is on the
  // document, so it also covers forms that a refresh puts in the page.

  document.addEventListener("submit", function (event) {
    var question = event.target.getAttribute("data-confirm");

    if (question && !window.confirm(question)) {
      event.preventDefault();
    }
  });

  if (!live) {
    return;
  }

  // The parts of the page that change are fetched again: when the stream
  // says something happened at the site, every two seconds while a deploy
  // is under way, and every ten seconds while there is no stream to say
  // so. A refresh is put off while the page is hidden, or while the person
  // has the keyboard in one of those parts or has selected text in it, so
  // that nothing is taken from under them. The Deploy form sits between
  // the parts and is left as it is.

  var FAST = 2000;
  var SLOW = 10000;
  var streaming = false;
  var timer = null;

  function busy() {
    return live.querySelector('[data-busy="1"]') !== null;
  }

  function inParts(node) {
    return Array.prototype.some.call(parts, function (part) {
      return part.contains(node);
    });
  }

  function inUse() {
    var selection = window.getSelection();
    var selecting = selection && !selection.isCollapsed && inParts(selection.anchorNode);

    return selecting || inParts(document.activeElement);
  }

  function schedule(soon) {
    window.clearTimeout(timer);

    if (soon !== undefined) {
      timer = window.setTimeout(refresh, soon);
    } else if (busy()) {
      timer = window.setTimeout(refresh, FAST);
    } else if (!streaming) {
      timer = window.setTimeout(refresh, SLOW);
    }
  }

  // Each part is replaced by the part of the same name in what the hub
  // sent.

  function replaceParts(html) {
    var fresh = document.createElement("div");

    fresh.innerHTML = html;

    Array.prototype.forEach.call(parts, function (part) {
      var name = part.getAttribute("data-live");
      var now = fresh.querySelector('[data-live="' + name + '"]');

      if (now) {
        part.innerHTML = now.innerHTML;
      }
    });
  }

  function refresh() {
    if (document.hidden || inUse()) {
      schedule(FAST);
      return;
    }

    fetch(live.getAttribute("data-url"), { headers: { Accept: "text/html" } })
      .then(function (response) {
        return response.ok ? response.text() : null;
      })
      .then(function (html) {
        if (html !== null && !inUse()) {
          replaceParts(html);
        }
      })
      .catch(function () {})
      .then(function () {
        schedule();
      });
  }

  schedule();

  // The log and the events. The page is loaded with the latest of each;
  // the stream sends them again from the start, then whatever follows.

  var log = document.getElementById("log");
  var logEmpty = document.getElementById("log-empty");
  var events = document.getElementById("events");
  var eventsEmpty = document.getElementById("events-empty");
  var feedState = document.getElementById("feed-state");
  var LOG_LINES_KEPT = 500;
  var EVENTS_KEPT = 50;

  if (!feed || !log || !events) {
    return;
  }

  function atEnd() {
    return log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  }

  // The log's lines are kept here and written to the page at most once a
  // frame, however many arrive, so a busy site's log does not tie the
  // page up.

  var lines = log.textContent === "" ? [] : log.textContent.split("\n");
  var drawing = false;

  function draw() {
    var follow = atEnd();

    drawing = false;
    log.textContent = lines.join("\n");

    if (lines.length) {
      logEmpty.hidden = true;
    }

    if (follow) {
      log.scrollTop = log.scrollHeight;
    }
  }

  function setLines(now) {
    lines = now.slice(-LOG_LINES_KEPT);

    if (!drawing) {
      drawing = true;
      window.requestAnimationFrame(draw);
    }
  }

  function cell(text, className) {
    var made = document.createElement("td");

    made.textContent = text;

    if (className) {
      made.className = className;
    }

    return made;
  }

  function when(unixMs) {
    var months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
    var date = new Date(unixMs);
    var two = function (number) {
      return (number < 10 ? "0" : "") + number;
    };

    return (
      date.getUTCDate() + " " + months[date.getUTCMonth()] + " " + two(date.getUTCHours()) + ":" +
      two(date.getUTCMinutes()) + ":" + two(date.getUTCSeconds()) + " UTC"
    );
  }

  // The newest event is the first row. An event the page already shows,
  // as after the stream is opened again, is not added twice.

  function addEvent(event) {
    if (events.querySelector('[data-sequence="' + event.sequence + '"]')) {
      return;
    }

    var row = document.createElement("tr");
    var type = document.createElement("code");
    var typeCell = document.createElement("td");

    type.textContent = event.type;
    typeCell.appendChild(type);
    row.setAttribute("data-sequence", event.sequence);
    row.appendChild(cell(when(event.time), "nowrap"));
    row.appendChild(typeCell);
    row.appendChild(cell(event.subject));
    row.appendChild(cell(event.message, event.level === "error" ? "error" : ""));

    // Events arrive oldest first, so each goes above those before it,
    // wherever its sequence number puts it.

    var before = null;

    Array.prototype.some.call(events.children, function (existing) {
      if (Number(existing.getAttribute("data-sequence")) < event.sequence) {
        before = existing;
        return true;
      }

      return false;
    });

    events.insertBefore(row, before);
    eventsEmpty.hidden = true;

    while (events.children.length > EVENTS_KEPT) {
      events.removeChild(events.lastElementChild);
    }
  }

  log.scrollTop = log.scrollHeight;

  if (!window.EventSource) {
    return;
  }

  // The stream is open only while the page is shown. A browser allows a
  // few connections to one host, and a stream holds one for as long as it
  // is open, so pages left in background tabs would use them all up.

  var stream = null;
  var refused = false;

  function open() {
    if (stream || refused || document.hidden) {
      return;
    }

    var source = new EventSource(feed.getAttribute("data-stream"));

    stream = source;

    source.addEventListener("open", function () {
      streaming = true;
      feedState.textContent = "following";
      schedule();
    });

    source.addEventListener("log-reset", function () {
      setLines([]);
    });

    // One event carries the lines that came together, a line of data each.

    source.addEventListener("log", function (message) {
      setLines(lines.concat(message.data.split("\n")));
    });

    // A busy site's log is sent as a sample, with how many lines were
    // left out before the ones that follow.

    source.addEventListener("log-skipped", function (message) {
      var count = Number(message.data);

      setLines(lines.concat("[" + count + (count === 1 ? " line" : " lines") + " left out]"));
    });

    source.addEventListener("event", function (message) {
      addEvent(JSON.parse(message.data));
    });

    source.addEventListener("changed", function () {
      schedule(300);
    });

    // The browser opens a stream that drops again by itself. One that was
    // refused, as where the hub cannot stream, is closed for good, and the
    // page goes back to asking.

    source.addEventListener("error", function () {
      streaming = false;
      refused = source.readyState === EventSource.CLOSED;
      feedState.textContent = refused ? "" : "connecting again";
      schedule();
    });
  }

  function close() {
    if (stream) {
      stream.close();
      stream = null;
      streaming = false;
      feedState.textContent = "";
    }
  }

  // A page shown again opens the stream, which sends the log and the
  // events from the start, and asks the hub for the rest at once.

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      close();
    } else {
      open();
      schedule(0);
    }
  });

  open();
})();
