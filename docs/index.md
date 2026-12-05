---
layout: default
title: Recipes
---

{% assign recipes = site.pages | where: 'recipe', true | sort: 'title' %}
<ul>
  {% for recipe in recipes %}
  <li><a href="{{ recipe.url | relative_url }}">{{ recipe.title | escape }}</a></li>
  {% endfor %}
</ul>
