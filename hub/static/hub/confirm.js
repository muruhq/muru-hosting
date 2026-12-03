// A form with data-confirm asks before it is sent, on the pages for
// accounts, groups and who is on a site.

(function () {
  "use strict";

  document.addEventListener("submit", function (event) {
    var question = event.target.getAttribute("data-confirm");

    if (question && !window.confirm(question)) {
      event.preventDefault();
    }
  });
})();
